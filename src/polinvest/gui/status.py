"""Sinalizador de status (canto inferior direito): o usuário sempre sabe o que está acontecendo.

Prioridade do que aparece:
1. atualizando a base (com o passo atual: "Fundos: informe diário 03/2024…") — azul, pulsando;
2. falha na última atualização — vermelho (até a próxima atualização bem-sucedida);
3. tarefas em segundo plano (carregando gráfico, Overview, lista de fundos, cotações) — âmbar;
4. tudo em dia: quando a base foi atualizada, até que data vão os dados, hora das cotações — verde.
A dica (tooltip) detalha tudo: cada tarefa em andamento e cada conjunto de dados com a última data.
"""

from __future__ import annotations

import html
from datetime import datetime

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from polinvest.gui import theme, workers

COLORS = {
    "updating": "#58a6ff",
    "failed": theme.DOWN,
    "busy": "#d29922",
    "idle": theme.UP,
    "stale": "#8b949e",
}


class Dot(QWidget):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(12, 12)
        self.color = QColor(COLORS["idle"])
        self.alpha = 255

    def paintEvent(self, _e: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QColor(self.color)
        c.setAlpha(self.alpha)
        p.setBrush(c)
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(1, 1, 10, 10)


class StatusIndicator(QWidget):
    clicked = Signal()  # abre o painel Atividades

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.clicked.emit()
        super().mousePressEvent(event)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 0, 8, 0)
        lay.setSpacing(6)
        self.dot = Dot()
        self.text = QLabel("")
        lay.addWidget(self.dot)
        lay.addWidget(self.text)
        self.state = "idle"
        # estado alimentado pela janela principal
        self.updating = False
        self.update_step = ""
        self.update_started: datetime | None = None
        self.last_update: datetime | None = None
        self.last_result = ""
        self.failure = ""
        self.data_until = ""  # "21/12/2026"
        self.datasets: list[tuple[str, str]] = []  # (nome, última data)
        self.store_busy = ""  # outro processo usando a base
        self.quotes_busy = False
        self.quotes_at = ""
        self.quotes_ok = (0, 0)
        self._pulse = QTimer(self)
        self._pulse.setInterval(80)
        self._pulse.timeout.connect(self._animate)
        self._phase = 0
        workers.activity().changed.connect(self.refresh_view)
        self.refresh_view()

    # entradas ---------------------------------------------------------------------------
    def set_updating(self, on: bool) -> None:
        self.updating = on
        if on:
            self.update_started = datetime.now()
            self.update_step = "iniciando…"
            self.failure = ""
        self.refresh_view()

    def set_step(self, text: str) -> None:
        if self.updating:
            self.update_step = text
        self.refresh_view()

    def update_finished(self, message: str, *, failed: bool) -> None:
        self.updating = False
        self.last_update = datetime.now()
        self.last_result = message
        self.failure = message if failed else ""
        self.refresh_view()

    def set_data(self, until: str, datasets: list[tuple[str, str]]) -> None:
        self.data_until = until
        self.datasets = datasets
        self.refresh_view()

    def set_store_busy(self, message: str) -> None:
        self.store_busy = message
        self.refresh_view()

    def set_quotes(self, busy: bool, at: str = "", ok: tuple[int, int] = (0, 0)) -> None:
        self.quotes_busy = busy
        if at:
            self.quotes_at, self.quotes_ok = at, ok
        self.refresh_view()

    # saída ------------------------------------------------------------------------------
    def describe(self) -> tuple[str, str]:
        """(estado, texto curto)."""
        jobs = [j for j in workers.activity().running() if j != "atualizando a base local"]
        if self.quotes_busy:
            jobs.append("cotações ao vivo")
        if self.updating:
            took = ""
            if self.update_started:
                secs = int((datetime.now() - self.update_started).total_seconds())
                took = f" ({secs // 60}:{secs % 60:02d})"
            return "updating", f"Atualizando a base{took}: {self.update_step}"
        if self.failure:
            return "failed", f"Falha na última atualização: {self.failure}"
        if self.store_busy:
            return (
                "busy",
                "Base em uso por outro processo (outra janela ou atualização pelo terminal); tentando de novo…",
            )
        if jobs:
            first = jobs[0]
            more = f" (+{len(jobs) - 1})" if len(jobs) > 1 else ""
            return "busy", f"Em segundo plano: {first}{more}…"
        parts = []
        if self.last_update:
            parts.append(f"Base atualizada às {self.last_update:%H:%M}")
        if self.data_until:
            parts.append(f"dados até {self.data_until}")
        if self.quotes_at:
            parts.append(f"cotações das {self.quotes_at[:5]}")
        if not parts:
            return "stale", "Pronto"
        return "idle", "Em dia · " + " · ".join(parts) if self.last_update else " · ".join(parts)

    def tooltip(self) -> str:
        e = html.escape
        rows: list[str] = []
        if self.updating:
            rows.append(f"<b>Atualizando a base local</b><br>{e(self.update_step)}")
        jobs = workers.activity().running()
        others = [j for j in jobs if j != "atualizando a base local"]
        if others or self.quotes_busy:
            items = [*others, *(["cotações ao vivo do painel"] if self.quotes_busy else [])]
            rows.append("<b>Em segundo plano</b><br>" + "<br>".join("• " + e(j) for j in items))
        if self.last_update:
            rows.append(
                f"<b>Última atualização</b>: {self.last_update:%d/%m %H:%M}<br>{e(self.last_result)}"
            )
        else:
            rows.append("<b>Última atualização</b>: nenhuma nesta sessão")
        if self.quotes_at:
            ok, tot = self.quotes_ok
            rows.append(f"<b>Cotações ao vivo</b>: {e(self.quotes_at)} ({ok}/{tot} disponíveis)")
        if self.datasets:
            body = "".join(
                f"<tr><td>{e(n)}</td><td style='padding-left:10px'>{e(d)}</td></tr>"
                for n, d in self.datasets
            )
            rows.append(f"<b>Último dado por conjunto</b><table>{body}</table>")
        return "<br><br>".join(rows)

    def refresh_view(self) -> None:
        self.state, text = self.describe()
        self.text.setText(text if len(text) <= 110 else text[:108] + "…")
        self.dot.color = QColor(COLORS[self.state])
        animate = self.state in ("updating", "busy")
        if animate and not self._pulse.isActive():
            self._pulse.start()
        elif not animate:
            self._pulse.stop()
            self.dot.alpha = 255
        self.dot.update()
        self.setToolTip(self.tooltip())

    def _animate(self) -> None:
        self._phase = (self._phase + 1) % 24
        self.dot.alpha = 90 + int(165 * abs(12 - self._phase) / 12)
        self.dot.update()
        if self._phase == 0 and self.updating:
            self.refresh_view()  # atualiza o cronômetro
