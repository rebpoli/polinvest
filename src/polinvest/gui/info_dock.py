"""Painel "Sobre": descrição do ticker/série em foco, com explicações e números da base local.

É um QDockWidget: fica acoplado à janela principal ou solto como janela à parte (botão de
destacar no título), e pode ser fechado e reaberto pela barra "Exibir".
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDockWidget, QTextBrowser, QWidget

from polinvest import describe, fmt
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
    b3 = _b3_info(key, db_path) if series_id is None and key not in SERIES else None
    if b3 is not None:
        b3_title, b3_meta, stats, extra = b3
        if key not in INDICATORS:
            title = b3_title
        meta += b3_meta
    elif series_id:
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


BDI_NAMES = {"02": "ação (lote padrão)", "12": "fundo imobiliário (FII)", "14": "ETF / fundo de índice",
             "34": "BDR", "35": "BDR", "36": "BDR", "08": "ação em recuperação judicial",
             "10": "direito/recibo de subscrição", "22": "bônus de subscrição"}  # fmt: skip


def _b3_info(
    key: str, db_path: Path | None
) -> tuple[str, list[tuple[str, str]], describe.Stats | None, str] | None:
    """Dados do ativo no COTAHIST: nome, tipo, liquidez, eventos e estatísticas ajustadas."""
    try:
        with DataStore(db_path, wait_seconds=1.0) as store:
            row = store.con.execute(
                "SELECT name, especi, bdi, isin, min(date) OVER (), avg(volume) OVER (ORDER BY date "
                "ROWS BETWEEN 62 PRECEDING AND CURRENT ROW) FROM b3_daily WHERE ticker = ? "
                "ORDER BY date DESC LIMIT 1",
                [key],
            ).fetchall()
            if not row:
                return None
            name, especi, bdi, isin, first, vol = row[0]
            events = store.get_b3_events(key)
            cash = events[events["kind"] == "cash"] if not events.empty else events
            adj = store.get_b3_adjusted(key, total_return=not cash.empty)
    except Exception:
        return None
    meta = [
        ("Nome na B3", f"{name} {especi}".strip()),
        ("Tipo", BDI_NAMES.get(str(bdi), f"BDI {bdi}")),
        ("ISIN", str(isin)),
        ("Negociado desde", f"{first:%d/%m/%Y}"),
        ("Volume médio (3 meses)", f"R$ {fmt.num(float(vol or 0) / 1e6, 1)} mi/dia"),
    ]
    splits = 0 if events.empty else int((events["kind"] == "split").sum())
    if splits:
        meta.append(("Desdobramentos/grupamentos", f"{splits} (preços já ajustados)"))
    extra = ""
    if not cash.empty:
        last = cash.sort_values("date_prior").tail(4)
        items = "".join(
            f"<li>{r.date_prior:%d/%m/%Y}: {r.label.title()} R$ {fmt.num(r.value, 4)}</li>"
            for r in last.itertuples()
        )
        extra = (
            f"<b>Proventos recentes</b> (data com):<ul style='margin:2px 0'>{items}</ul>"
            f"Estatísticas em <b>retorno total</b> (proventos reinvestidos), com proventos conhecidos "
            f"desde {min(cash['date_prior']):%m/%Y}."
        )
    else:
        extra = "Estatísticas sobre o preço (sem proventos conhecidos na base)."
    stats = describe.compute_stats(adj["close"], is_rate=False) if len(adj) > 20 else None
    return f"{key} · {name}", meta, stats, extra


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
