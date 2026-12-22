"""Sessão Status: saúde do sistema num lugar só.

Em cima, as ações (atualizar a base com escopo, ler regulamentos, provedor Yahoo) e um quadro
por área — base local, fundos, regulamentos, cotações do dia — com os avisos do que está
atrasado ou falhando. Embaixo, em abas: Atividades (o que roda agora e o registro) e Séries da
base (a antiga tela Dados: cobertura, qualidade e gráfico de cada série).
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polinvest import fmt
from polinvest.data.sources import cvm_docs
from polinvest.data.store import DataStore, SeriesStatus
from polinvest.gui import icons, theme, workers
from polinvest.gui.activity_panel import ActivityView
from polinvest.gui.data_page import DataPage

STALE_DAYS = {"D": 7, "W": 14, "M": 70, "Q": 140}  # atraso tolerado por frequência da série
OK, WARN, BAD = "#3fb950", "#e3b341", "#ff7b72"


def stale_series(statuses: list[SeriesStatus], today: date | None = None) -> list[str]:
    """Séries que deveriam ter dado mais recente (pela frequência) ou que têm erros."""
    today = today or date.today()
    out = []
    for st in statuses:
        last = st.last_date
        freq = (st.frequency or "D")[:1].upper()
        if st.errors:
            out.append(f"{st.series_id}: {st.errors} erro(s) de validação")
        elif last is None:
            out.append(f"{st.series_id}: sem dados")
        elif (today - last).days > STALE_DAYS.get(freq, 7):
            out.append(f"{st.series_id}: último dado em {last:%d/%m/%Y}")
    return out


class Card(QFrame):
    """Quadro de uma área: título com sinal (verde/amarelo/vermelho) e linhas de texto."""

    def __init__(self, title: str) -> None:
        super().__init__()
        self.setObjectName("card")
        self.setStyleSheet(
            f"QFrame#card {{ border: 1px solid {theme.WINDOW_BORDER}; border-radius: 6px; }}"
        )
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        self.title = QLabel(title)
        self.body = QLabel("…")
        self.body.setWordWrap(True)
        self.body.setTextFormat(Qt.TextFormat.RichText)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(self.title)
        lay.addWidget(self.body, 1)
        self._name = title

    def show(self, level: str, lines: list[str]) -> None:  # type: ignore[override]
        color = {"ok": OK, "warn": WARN, "bad": BAD}.get(level, theme.MUTED)
        self.title.setText(f'<b><span style="color:{color}">●</span> {self._name}</b>')
        self.body.setText("<br>".join(lines))


REPO_URL = "https://github.com/rebpoli/polinvest"


def about_label() -> QLabel:
    """Rodapé: versão, licença, código-fonte, privacidade e crédito da assinatura de código."""
    from polinvest import __version__

    link = f'style="color:{theme.ACCENT}"'
    label = QLabel(
        f"Polinvest {__version__} · software livre (AGPL-3.0) · "
        f'<a {link} href="{REPO_URL}">código-fonte</a> · '
        f'<a {link} href="{REPO_URL}/blob/main/PRIVACY.md">privacidade</a> (não coleta '
        "nem envia dados seus) · assinatura de código gratuita por "
        f'<a {link} href="https://about.signpath.io/">SignPath.io</a>, certificado da '
        f'<a {link} href="https://signpath.org/">SignPath Foundation</a>'
    )
    label.setObjectName("muted")
    label.setOpenExternalLinks(True)
    label.setWordWrap(True)
    return label


class StatusPage(QWidget):
    open_funds = Signal()

    def __init__(self, data_page: DataPage, db_path: Path | None, yahoo: QAction,
                 parent: QWidget | None = None) -> None:  # fmt: skip
        super().__init__(parent)
        self._db_path = db_path
        self.data_page = data_page
        self.last_update = ""  # mensagem do fim da última atualização
        self.last_update_failed = False
        self.last_update_at: datetime | None = None
        self.store_busy = ""
        self.quotes = ("", (0, 0))
        self.reg_running = False
        self._summary: dict[str, object] = {}

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 18, 24, 12)
        head = QHBoxLayout()
        title = QLabel("Status do sistema")
        title.setObjectName("pageTitle")
        head.addWidget(title)
        self.health = QLabel("")
        head.addWidget(self.health, 1)
        lay.addLayout(head)

        bar = QHBoxLayout()
        # os controles de atualização são os da base (mesmos sinais), trazidos para cá
        bar.addWidget(data_page.update_btn)
        bar.addWidget(data_page.scope)
        self.reg_btn = icons.button(
            "Ler regulamentos", "doc", "Robô de regulamentos (taxas)",
            "Lê na CVM o anexo/regulamento vigente de cada fundo e extrai as taxas. Roda em "
            "segundo plano, em paralelo; acompanhe em Atividades. Clique de novo para parar.",
        )  # fmt: skip
        bar.addWidget(self.reg_btn)
        ybtn = QToolButton()
        ybtn.setDefaultAction(yahoo)
        ybtn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        bar.addWidget(ybtn)
        data_page.title.hide()  # dentro da aba "Séries da base" o título sobra
        data_page.layout().setContentsMargins(0, 8, 0, 0)  # type: ignore[union-attr]
        bar.addWidget(data_page.progress, 1)
        lay.addLayout(bar)

        grid = QGridLayout()
        grid.setSpacing(10)
        self.cards = {
            "base": Card("Base local"),
            "update": Card("Última atualização"),
            "funds": Card("Fundos"),
            "regs": Card("Regulamentos (taxas)"),
            "quotes": Card("Cotações do dia"),
            "warnings": Card("Avisos"),
        }
        for i, card in enumerate(self.cards.values()):
            grid.addWidget(card, i // 3, i % 3)
        lay.addLayout(grid)

        self.tabs = QTabWidget()
        self.activity = ActivityView()
        self.tabs.addTab(self.activity, "Atividades")
        self.tabs.addTab(data_page, "Séries da base")
        lay.addWidget(self.tabs, 1)
        lay.addWidget(about_label())

        workers.activity().changed.connect(self.refresh_view)
        workers.activity().logged.connect(self._logged)
        data_page.data_changed.connect(self.reload)
        data_page.update_finished.connect(self._update_finished)
        data_page.store_busy.connect(self._busy)
        self._timer = QTimer(self)  # números da base revistos de tempos em tempos
        self._timer.setInterval(60_000)
        self._timer.timeout.connect(self.reload)
        self._timer.start()
        self.errors_seen: list[str] = []
        self.reload()

    # entradas -------------------------------------------------------------------------------
    def _update_finished(self, msg: str, failed: bool) -> None:
        self.last_update, self.last_update_failed = msg, failed
        self.last_update_at = datetime.now()
        self.reload()

    def _busy(self, text: str) -> None:
        self.store_busy = text
        self.refresh_view()

    def _logged(self, line: str) -> None:
        if "✗ " in line:
            self.errors_seen = [*self.errors_seen, line][-5:]
            self.refresh_view()

    def set_quotes(self, at: str, ok: tuple[int, int]) -> None:
        if at:
            self.quotes = (at, ok)
            self.refresh_view()

    def set_reg_running(self, on: bool) -> None:
        self.reg_running = on
        self.reg_btn.setText("Parar leitura" if on else "Ler regulamentos")
        self.refresh_view()

    def reload(self) -> None:
        """Lê os números da base em segundo plano (não trava a tela)."""
        db = self._db_path

        def task(_p: object) -> dict[str, object]:
            with DataStore(db) as store:
                return store.system_summary()

        job = workers.Job(task, "lendo o status da base")
        job.signals.done.connect(self._loaded)
        job.signals.failed.connect(lambda _m: self.refresh_view())
        workers.start(job)

    def _loaded(self, summary: object) -> None:
        if isinstance(summary, dict):
            self._summary = summary
        self.refresh_view()

    # saída ----------------------------------------------------------------------------------
    def refresh_view(self) -> None:
        s = self._summary
        warnings: list[str] = []
        st = self.data_page._statuses
        filled = [x.last_date for x in st if x.last_date]
        size = s.get("db_bytes")
        stale = stale_series(st)
        self.cards["base"].show(
            "bad" if self.store_busy else ("warn" if stale else "ok"),
            [
                f"{len(st)} séries e conjuntos de dados",
                f"dados até {max(filled):%d/%m/%Y}" if filled else "sem dados ainda",
                f"arquivo: {fmt.num(int(size) / 1e9, 2)} GB" if isinstance(size, int) else "",
                f'<span style="color:{BAD}">{self.store_busy}</span>' if self.store_busy else "",
            ],
        )
        warnings += [f"Série atrasada — {x}" for x in stale[:6]]
        if len(stale) > 6:
            warnings.append(f"… e mais {len(stale) - 6} séries atrasadas (aba Séries da base)")

        updating = "atualizando a base local" in workers.activity().running()
        if updating:
            self.cards["update"].show("ok", ["em andamento — veja Atividades"])
        elif self.last_update_at:
            self.cards["update"].show(
                "bad" if self.last_update_failed else "ok",
                [f"{self.last_update_at:%d/%m %H:%M}", self.last_update],
            )
            if self.last_update_failed:
                warnings.append(f"Última atualização com falha: {self.last_update}")
        else:
            self.cards["update"].show("", ["nenhuma nesta sessão do app",
                                           "a diária roda sozinha ao abrir, se passou do prazo"])  # fmt: skip

        active, with_fee = s.get("funds_active"), s.get("funds_with_fee")
        last = s.get("funds_last")
        funds_lines = []
        if isinstance(active, int) and active:
            funds_lines.append(f"{active:,} fundos ativos".replace(",", "."))
            if isinstance(last, date):
                funds_lines.append(f"cotas até {last:%d/%m/%Y}")
            if isinstance(with_fee, int):
                pct = with_fee / active * 100
                funds_lines.append(
                    f"{pct:.0f}% com taxa conhecida ({with_fee:,})".replace(",", ".")
                )
            if isinstance(s.get("funds_nested"), int):
                funds_lines.append(
                    f"{s['funds_nested']:,} com aviso de taxa em fundos investidos".replace(
                        ",", "."
                    )
                )
            cda = s.get("cda_last")
            if isinstance(cda, date):
                funds_lines.append(f"carteiras (CDA) até {cda:%m/%Y}")
            stale_funds = isinstance(last, date) and (date.today() - last).days > 7
            if stale_funds:
                warnings.append(f"Cotas dos fundos paradas em {last:%d/%m/%Y} — atualize os fundos")
            self.cards["funds"].show("warn" if stale_funds else "ok", funds_lines)
        else:
            self.cards["funds"].show(
                "warn", ["base de fundos vazia", "use Atualizar dados → Fundos"]
            )

        rc = s.get("reg_checked")
        checked = rc if isinstance(rc, int) else 0
        reg_lines = [
            "lendo agora (veja Atividades)" if self.reg_running else "parado",
            f"{checked:,} consultados: {s.get('reg_ok') or 0:,} lidos, {s.get('reg_partial') or 0:,} "
            f"só o teto, {s.get('reg_failed') or 0:,} sem leitura".replace(",", "."),
        ]
        if isinstance(active, int) and active:
            reg_lines.append(f"faltam ~{max(0, active - checked):,} fundos".replace(",", "."))
        reg_last = s.get("reg_last")
        if isinstance(reg_last, datetime):
            reg_lines.append(f"último em {reg_last:%d/%m %H:%M}")
        level = "ok"
        if not cvm_docs.pdf_available():
            level = "bad"
            reg_lines.append(
                f'<span style="color:{BAD}">sem leitor de PDF (pdftotext ou pypdf)</span>'
            )
            warnings.append("Robô de regulamentos parado: instale poppler-utils ou pypdf")
        self.cards["regs"].show(level, reg_lines)

        at, (ok_n, total) = self.quotes
        if at:
            qlevel = "ok" if ok_n == total else ("warn" if ok_n else "bad")
            self.cards["quotes"].show(qlevel, [f"última às {at}",
                                               f"{ok_n} de {total} indicadores com valor"])  # fmt: skip
            if ok_n < total:
                warnings.append(
                    f"Cotações: {total - ok_n} indicadores sem valor na última consulta"
                )
        else:
            self.cards["quotes"].show("", ["aguardando a primeira consulta"])

        warnings += [f"Falha: {e.split('✗ ', 1)[1]}" for e in self.errors_seen]
        self.cards["warnings"].show(
            "warn" if warnings else "ok",
            [f"• {w}" for w in warnings[:10]] or ["nada falhando"],
        )
        bad = sum(1 for c in ("base", "update", "regs", "quotes") if self._level(c) == BAD)
        self.health.setText(
            f'<span style="color:{BAD if bad else (WARN if warnings else OK)}">● '
            + ("tudo em dia" if not warnings else f"{len(warnings)} aviso(s)")
            + "</span>"
        )

    def _level(self, key: str) -> str:
        return BAD if BAD in self.cards[key].title.text() else ""
