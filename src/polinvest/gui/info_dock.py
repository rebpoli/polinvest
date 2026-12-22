"""Painel "Sobre": descrição do ticker/série em foco, com explicações e números da base local.

É um QDockWidget: fica acoplado à janela principal ou solto como janela à parte (botão de
destacar no título), e pode ser fechado e reaberto pela barra "Exibir".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pandas as pd
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QDockWidget, QTextBrowser, QWidget

from polinvest import describe, fmt
from polinvest.data.catalog import SERIES, Kind
from polinvest.data.store import DataStore
from polinvest.data.transforms import accumulate
from polinvest.quotes.catalog import INDICATORS

WELCOME = (
    "<h2 style='margin:0'>Sobre</h2><p>Clique num indicador do painel <b>Mercado hoje</b>, "
    "numa série em <b>Status → Séries da base</b> ou abra um gráfico: aqui aparece o que ele é, como ler, "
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
    if key.startswith("FI:"):
        return describe_fund(key.removeprefix("FI:"), db_path)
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


def _pct(v: object, digits: int = 2, *, signed: bool = False) -> str:
    if not isinstance(v, (int, float)) or v != v:
        return "—"
    return (
        fmt.signed_pct(float(v) * 100, digits) if signed else fmt.num(float(v) * 100, digits) + " %"
    )


def _perf_text(v: object) -> str:
    """Taxa de performance: número vira "20% do que exceder o índice"; texto passa como está."""
    if v is None or v == "":
        return "—"
    try:
        x = float(str(v).replace(",", "."))
    except ValueError:
        return str(v)
    return (
        "não há" if x == 0 else f"{fmt.num(x, 2).rstrip('0').rstrip(',')}% do que exceder o índice"
    )


def describe_fund(fund_id: str, db_path: Path | None) -> str:
    """Cadastro, lâmina e números de um fundo (CVM)."""
    import html

    try:
        with DataStore(db_path, wait_seconds=1.0) as store:
            info = store.fund_info(fund_id)
            holdings = store.fund_holdings(fund_id)
    except Exception:
        info, holdings = {}, []
    e = html.escape

    def g(k: str) -> Any:
        v = info.get(k)
        return None if v is None or (isinstance(v, float) and v != v) or v == "" else v

    name = str(g("lamina.fantasy_name") or g("registry.name") or fund_id)
    cnpj = fund_id.split("-")[0]
    cnpj_fmt = (
        f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}" if len(cnpj) == 14 else cnpj
    )
    parts = [
        f"<h2 style='margin:0'>{e(name)}</h2><div style='color:#8b949e'>Fundo · CNPJ {e(cnpj_fmt)}</div>"
    ]
    import re

    from polinvest.data.sources.cvm import PREV_PATTERN

    if re.search(PREV_PATTERN, str(g("registry.name") or "").upper()) or str(
        g("registry.classe_anbima") or ""
    ).lower().startswith("previd"):
        parts.append(
            "<p style='color:#d29922'>Fundo de previdência: o único cotista é a seguradora. "
            "Você investe por um plano PGBL ou VGBL dela, e a cota já reflete a taxa de "
            "administração do fundo, mas não a taxa de carregamento nem o IR do plano.</p>"
        )
    obj = g("lamina.objetivo")
    if obj:
        parts.append(f"<h4>Objetivo</h4><p>{e(str(obj))}</p>")
    pol = g("lamina.politica")
    if pol:
        txt = str(pol)
        parts.append(
            f"<h4>Política de investimento</h4><p>{e(txt[:600])}{'…' if len(txt) > 600 else ''}</p>"
        )

    def table(title: str, rows: list[tuple[str, str]]) -> None:
        rows = [(k, v) for k, v in rows if v and v != "—"]
        if rows:
            body = "".join(
                f"<tr><td style='color:#8b949e;padding-right:10px'>{e(k)}</td><td>{e(v)}</td></tr>"
                for k, v in rows
            )
            parts.append(f"<h4>{e(title)}</h4><table>{body}</table>")

    last_q = g("stats.last_date")
    upto = f", até {last_q:%d/%m/%Y}" if hasattr(last_q, "strftime") else ""
    risk = g("lamina.risco")
    taxa, taxa_src = None, ""
    for key, src in (
        ("lamina.taxa_adm", "lâmina"),
        ("extrato.taxa_adm", "extrato CVM"),
        ("registry.taxa_adm", "cadastro antigo"),
        ("fee_hist.taxa_adm", "histórico do cadastro CVM"),
    ):
        if g(key) is not None:
            taxa, taxa_src = g(key), src
            when = (
                g("lamina.date")
                if key.startswith("lamina")
                else g("extrato.date")
                if key.startswith("extrato")
                else None
            )
            if hasattr(when, "strftime"):
                taxa_src += f" de {when:%m/%Y}"
            if key.startswith("fee_hist") and g("fee_hist.desde") is not None:
                d = g("fee_hist.desde")
                taxa_src += f", desde {d:%m/%Y}; pode ter mudado" if hasattr(d, "strftime") else ""
            break
    days = g("lamina.dias_cotizacao")
    pay = g("lamina.dias_pagamento")
    ext_days = g("extrato.dias_resgate")
    if ext_days is not None:
        kind = "corridos" if "corrid" in str(g("extrato.tipo_dia") or "") else "úteis"
        resgate = f"D+{int(float(ext_days))} ({kind}) do pedido até o dinheiro (extrato CVM)"
    elif isinstance(days, (int, float)):
        resgate = f"cotização D+{int(float(days))}, pagamento D+{int(float(pay or 0))} (lâmina)"
    else:
        resgate = "—"

    if g("rating.tipo"):
        from polinvest.market.fund_rating import BY_CODE, RISK_LEVELS, WEIGHTS, star_text

        cls = BY_CODE.get(str(g("rating.tipo")))
        rows = []
        for field, label, shown in (
            ("tipo", "Tipo", f"{g('rating.tipo')} — {cls.name}" if cls else str(g("rating.tipo"))),
            (
                "risco",
                "Risco",
                f"{g('rating.risco')} · {RISK_LEVELS.get(int(g('rating.risco') or 0), '')}",
            ),
            ("liquidez", "Liquidez", str(g("rating.liquidez") or "—")),
            ("credito", "Crédito", str(g("rating.credito") or "—")),
        ):
            manual = " ✎ ajustado à mão" if g(f"rating.{field}_manual") else ""
            why = e(str(g(f"rating.{field}_why") or ""))
            rows.append(
                f"<tr><td style='color:#8b949e;padding-right:10px;vertical-align:top'>{label}</td>"
                f"<td><b>{e(shown)}</b>{e(manual)}<br><span style='color:#8b949e'>{why}</span></td></tr>"
            )
        stars = g("rating.stars")
        if g("rating.suspeito"):
            nota = ("<b style='color:#f0883e'>⚠ sem nota: dados suspeitos</b><br>"
                    f"<span style='color:#8b949e'>{e(str(g('rating.suspeito_why') or ''))}. "
                    "Fica fora da comparação dos pares; se conferiu, clique direito → Dados da cota.</span>")  # fmt: skip
        elif stars is not None and not pd.isna(stars):
            detail = []
            for crit, (col, _hi, _w) in WEIGHTS.items():
                pv = g(f"rating.p_{col}")
                if pv is not None:
                    detail.append(f"{crit}: melhor que {float(pv) * 100:.0f}%")
            sc = g("rating.score")
            num = (
                f"{fmt.num(float(sc) * 10, 1)} de 10 · "
                if isinstance(sc, (int, float)) and sc == sc
                else ""
            )
            nota = (f"<b style='color:#e3b341'>{num}{star_text(stars)}</b> entre {int(g('rating.peers') or 0)} fundos "
                    f"{e(str(g('rating.grupo') or g('rating.tipo')))}<br><span style='color:#8b949e'>{e('; '.join(detail))}</span>")  # fmt: skip
        else:
            nota = "<span style='color:#8b949e'>sem nota (menos de 12 meses de cota ou poucos pares)</span>"
        rows.append(
            f"<tr><td style='color:#8b949e;padding-right:10px;vertical-align:top'>Nota</td><td>{nota}</td></tr>"
        )
        parts.append("<h4>Classificação efetiva</h4><table>" + "".join(rows) + "</table>"
                     f"<p style='color:#8b949e'>Nota com cotas{upto.replace(',', '') or ''}. "
                     "Ajuste com o clique direito na tabela de fundos.</p>")  # fmt: skip

    table(f"Números (cota diária da CVM{upto})", [
        ("Última cota", f"{fmt.num(float(g('stats.quota') or 0), 6)} em {g('stats.last_date'):%d/%m/%Y}" if g("stats.last_date") else "—"),
        ("Cota desde", f"{g('stats.first_date'):%d/%m/%Y}" if g("stats.first_date") else "—"),
        ("12 meses", _pct(g("stats.ret_12m"), 1, signed=True)),
        ("3 anos (a.a.)", _pct(g("stats.ret_36m_aa"), 1, signed=True)),
        ("5 anos (a.a.)", _pct(g("stats.ret_60m_aa"), 1, signed=True)),
        ("Volatilidade (12 meses)", _pct(g("stats.vol_12m"), 1)),
        ("Pior queda (3 anos)", _pct(g("stats.max_dd_36m"), 1)),
        ("Patrimônio", f"R$ {fmt.num(float(g('stats.pl') or 0) / 1e6, 1)} mi" if g("stats.pl") else "—"),
        ("Cotistas", fmt.num(float(g("stats.holders") or 0), 0) if g("stats.holders") else "—"),
    ])  # fmt: skip
    aplic = g("lamina.aplic_min") if g("lamina.aplic_min") is not None else g("extrato.aplic_min")
    carencia = g("extrato.carencia")
    if g("portfolio.date"):
        from polinvest.data.sources.cvm import CDA_BUCKETS

        bars = []
        for code, name in CDA_BUCKETS.items():
            w = float(g(f"portfolio.{code}") or 0.0)
            if w >= 0.005:
                bars.append(
                    f"<tr><td style='padding-right:8px'>{e(name)}</td><td style='text-align:right'>"
                    f"{fmt.num(w * 100, 0)}%</td><td><div style='background:#58a6ff;height:8px;"
                    f"width:{max(2, int(w * 120))}px'></div></td></tr>"
                )
        top = "".join(
            f"<tr><td style='padding-right:8px'>{e(label[:48])}</td>"
            f"<td style='text-align:right'>{fmt.num(w * 100, 1)}%</td></tr>"
            for label, _b, w in holdings[:8]
        )
        levels = int(g("portfolio.levels") or 0)
        via = f"; aberta através de {levels} nível(is) de fundos investidos" if levels else ""
        when = g("portfolio.date")
        detail_when = g("portfolio.detail_date") or when
        hidden = float(g("portfolio.sigilo") or 0.0)
        secret = (
            f" {fmt.num(hidden * 100, 0)}% dela está em sigilo (a regra permite omitir o ativo por até "
            "6 meses; o grupo é informado)."
            if hidden >= 0.01
            else ""
        )
        older = (
            f"última carteira aberta, de {detail_when:%m/%Y}"
            if hasattr(detail_when, "strftime") and detail_when != when
            else f"carteira de {detail_when:%m/%Y}"
            if hasattr(detail_when, "strftime")
            else ""
        )
        parts.append(
            f"<h4>Carteira (CVM, resumo de {when:%m/%Y})</h4><table>{''.join(bars)}</table>"
            f"<p style='color:#8b949e'>Composição e Diversificação das Aplicações de {when:%m/%Y}{via}.{secret}</p>"
            + (
                f"<b>Maiores posições</b> <span style='color:#8b949e'>({older})</span><table>{top}</table>"
                if top
                else ""
            )
        )

    if g("style.bench"):
        from polinvest.market.fund_style import SHORT as BSHORT

        bench = str(g("style.bench"))
        rows_s = [
            ("Índice de comparação", BSHORT.get(bench, bench)),
            ("Por quê", str(g("style.bench_why") or "")),
            ("Mistura de estilo", str(g("style.style_mix") or "—")),
            ("Estilo explica", _pct(g("style.r2"), 0) + " da oscilação semanal"),
            ("12 meses vs índice", _pct(g("style.excess_12m"), 1, signed=True)
             + f" (índice {_pct(g('style.bench_12m'), 1)})"),
            ("Desvio vs índice", _pct(g("style.te"), 1) + " a.a."),
        ]  # fmt: skip
        ir_v = g("style.info_ratio")
        if isinstance(ir_v, (int, float)) and ir_v == ir_v:
            rows_s.append(("Razão de informação", fmt.num(float(ir_v), 2)))
        up, down = g("style.up_capture"), g("style.down_capture")
        if (
            isinstance(up, (int, float))
            and up == up
            and isinstance(down, (int, float))
            and down == down
        ):
            rows_s.append(("Captura alta / queda", f"{up * 100:.0f}% / {down * 100:.0f}%"))
        wk = g("style.weeks")
        span = (
            f", {int(wk)} semanas{upto.replace(', até', ' até')}"
            if isinstance(wk, (int, float)) and wk == wk
            else ""
        )
        table(f"Estilo e índice (retornos semanais{span})", rows_s)

    fee_rows: list[tuple[str, str]] = []
    tot = g("fee_total.taxa_total")
    if isinstance(tot, (int, float)) and tot == tot:
        src = str(g("fee_total.taxa_propria_src") or "")
        own_v = g("fee_total.taxa_propria")
        fee_rows.append(("Taxa total", f"{fmt.num(float(tot), 2)} % a.a."))
        if isinstance(own_v, (int, float)) and own_v == own_v:
            fee_rows.append(("Taxa própria", f"{fmt.num(float(own_v), 2)} % a.a. ({src})"))
        if g("fee_total.aviso"):
            fee_rows.append(("⚠ Fundos investidos", str(g("fee_total.aviso"))))
    if g("regdoc.status") in ("ok", "parcial"):

        def pc(key: str) -> str:
            v = g(f"regdoc.{key}")
            return f"{fmt.num(float(v), 2)}%" if isinstance(v, (int, float)) and v == v else "—"

        parts = [f"{name} {pc(k)}" for name, k in (("adm.", "adm"), ("gestão", "gestao"),
                 ("distribuição máx.", "distrib_max"), ("previdência", "estrut"), ("global", "global"))
                 if pc(k) != "—"]  # fmt: skip
        teto = pc("total_max")
        docs = str(g("regdoc.docs") or "").replace("|", ", ")
        vig = g("regdoc.vigencia")
        fee_rows.append(("Regulamento (CVM)", "; ".join(parts) + (f"; teto {teto} a.a." if teto != "—" else "")
                         + (" — a taxa máxima já inclui a dos fundos investidos" if g("regdoc.nested_included") else "")))  # fmt: skip
        if g("regdoc.custodia_max") is not None:
            fee_rows.append(("Custódia (máx.)", pc("custodia_max") + " a.a."))
        fee_rows.append(("Documento", f"{docs}" + (f", vigente desde {vig:%d/%m/%Y}" if hasattr(vig, "strftime") else "")
                         + (f" · lido em {g('regdoc.checked_at'):%d/%m/%Y}" if hasattr(g("regdoc.checked_at"), "strftime") else "")))  # fmt: skip
    elif g("regdoc.status") == "falhou":
        fee_rows.append(
            (
                "Regulamento (CVM)",
                "baixado, mas as taxas não foram lidas automaticamente (fica para revisão)",
            )
        )
    table("Custos e regras (CVM)", [
        *fee_rows,
        ("Taxa de adm. (lâmina/extrato/cadastro)", f"{fmt.num(float(taxa), 2)} % a.a. ({taxa_src})" if isinstance(taxa, (int, float)) else "não informada nesses arquivos"),
        ("Taxa de performance", _perf_text(g("lamina.taxa_perf") or g("extrato.taxa_perf") or g("regdoc.performance") or g("registry.taxa_perf"))),
        ("Risco (1 a 5, do gestor)", f"{int(float(risk))}" if isinstance(risk, (int, float)) else "—"),
        ("Aplicação mínima", f"R$ {fmt.num(float(aplic), 2)}" if isinstance(aplic, (int, float)) else "—"),
        ("Resgate", resgate),
        ("Carência", f"{int(float(carencia))} dias" if isinstance(carencia, (int, float)) and carencia > 0 else "—"),
        ("Condomínio", str(g("extrato.condominio") or "—")),
        ("Regras do extrato de", f"{g('extrato.date'):%m/%Y}" if hasattr(g("extrato.date"), "strftime") else "—"),
        ("Crédito privado", f"até {fmt.num(float(g('lamina.pct_credito_privado') or 0), 0)} % do PL" if g("lamina.pct_credito_privado") else "—"),
        ("Exterior", f"até {fmt.num(float(g('lamina.pct_exterior') or 0), 0)} % do PL" if g("lamina.pct_exterior") else "—"),
        ("Remuneração do distribuidor", str(g("lamina.remun_distribuidor") or "—")[:200]),
    ])  # fmt: skip
    table("Cadastro (CVM)", [
        ("Classificação ANBIMA", str(g("registry.classe_anbima") or "—")),
        ("Classe CVM", str(g("registry.classe") or g("registry.kind") or "—")),
        ("Benchmark", str(g("registry.benchmark") or g("lamina.indice_ref") or "—")),
        ("Público-alvo", str(g("registry.publico") or "—")),
        ("Gestor", str(g("registry.gestor") or "—")),
        ("Administrador", str(g("registry.administrador") or "—")),
        ("Situação", str(g("registry.situacao") or "—")),
        ("Lâmina de", f"{g('lamina.date'):%m/%Y}" if g("lamina.date") else "sem lâmina (fundo não oferecido ao público geral?)"),
    ])  # fmt: skip
    site = g("lamina.site")
    links = [
        f"<a href='https://web.cvm.gov.br/app/fundosweb/#/consultaPublica'>Consulta pública na CVM</a> (CNPJ {e(cnpj_fmt)})"
    ]
    if site:
        url = str(site) if str(site).startswith("http") else "https://" + str(site)
        links.append(f"<a href='{e(url)}'>Site do fundo / lâmina</a>")
    parts.append("<h4>Documentos</h4><p>" + "<br>".join(links) + "</p>")
    parts.append("<p style='color:#8b949e'>Rentabilidade passada não garante resultados futuros. Cotas já "
                 "líquidas de taxas; sem impostos (come-cotas e IR no resgate).</p>")  # fmt: skip
    return "".join(parts)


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
        super().__init__("Sobre", parent)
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
        # preso à janela: coluna estreita e alta; solto (detach): janela larga e baixa
        self.topLevelChanged.connect(self._on_floating)

    DETACHED_SIZE = (680, 460)

    def _on_floating(self, floating: bool) -> None:
        if floating:
            w, h = self.DETACHED_SIZE
            self.resize(w, h)
            # botão "soltar" ou duplo clique: posiciona; arrastando com o mouse, deixa onde o usuário levar
            if QApplication.mouseButtons() == Qt.MouseButton.NoButton:
                QTimer.singleShot(0, self.place_detached)

    def place_detached(self) -> None:
        """À esquerda da janela principal se couber na tela; senão, no meio da tela."""
        main = self.parentWidget()
        screen = (main.screen() if main is not None else None) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        w, h = self.width(), self.height()
        if main is not None:
            frame = main.frameGeometry()
            if frame.left() - w - 8 >= area.left():
                y = min(max(frame.top(), area.top()), area.bottom() - h)
                self.move(frame.left() - w - 8, y)
                return
        self.move(area.center().x() - w // 2, area.center().y() - h // 2)

    def show_html(self, key: str, html: str) -> None:
        """Conteúdo pronto (ex.: carteira selecionada no Otimizador)."""
        self.key = key
        self.view.setHtml(html)

    def show_key(self, key: str, force: bool = False) -> None:
        if not key or (key == self.key and not force):
            return
        self.key = key
        self.view.setHtml(describe_key(key, self._db_path))
