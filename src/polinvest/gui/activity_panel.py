"""Painel Atividades: o que está rodando em segundo plano e o registro do que foi feito.

Em cima, as tarefas em andamento (há quanto tempo e a última mensagem); embaixo, o registro com
hora de cada passo (atualização da base, robô de regulamentos, cálculos). O registro também vai
para ``atividades.log`` na pasta de dados, para consulta depois de fechar o app.
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QDockWidget,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from polinvest.gui import workers


class ActivityView(QWidget):
    """Tarefas em andamento + registro (usado na sessão Status e no painel acoplável)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        body = self
        lay = QVBoxLayout(body)
        lay.setContentsMargins(6, 6, 6, 6)
        self.summary = QLabel("Nada rodando.")
        self.summary.setObjectName("muted")
        lay.addWidget(self.summary)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Tarefa", "Tempo", "Agora"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setMaximumHeight(96)
        lay.addWidget(self.table)
        head = QHBoxLayout()
        title = QLabel("Registro")
        title.setObjectName("muted")
        head.addWidget(title, 1)
        copy = QPushButton("Copiar")
        copy.setToolTip("Copia o registro para a área de transferência")
        copy.clicked.connect(self._copy)
        clear = QPushButton("Limpar")
        clear.setToolTip("Limpa o registro da tela (o arquivo atividades.log fica)")
        clear.clicked.connect(self._clear)
        head.addWidget(copy)
        head.addWidget(clear)
        lay.addLayout(head)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(QFont("monospace", 9))
        self.log.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        lay.addWidget(self.log, 1)
        act = workers.activity()
        for line in act.log:
            self.log.appendPlainText(line)
        act.logged.connect(self._append)
        act.changed.connect(self.refresh)
        self._timer = QTimer(self)  # o tempo decorrido anda mesmo sem mensagens novas
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    def _append(self, line: str) -> None:
        bar = self.log.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 2
        self.log.appendPlainText(line)
        if at_end:  # não puxa a tela se o usuário rolou para ler algo antigo
            bar.setValue(bar.maximum())

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self.log.toPlainText())

    def _clear(self) -> None:
        self.log.clear()
        workers.activity().log.clear()

    def refresh(self) -> None:
        if not self.isVisible():
            return
        rows = workers.activity().details()
        self.table.setRowCount(len(rows))
        for r, (label, secs, last) in enumerate(rows):
            for c, text in enumerate((label, workers.duration(secs), last or "…")):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                if c == 1:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                self.table.setItem(r, c, item)
        self.summary.setText(
            f"{len(rows)} tarefa(s) em andamento." if rows else "Nada rodando agora."
        )


class ActivityDock(QDockWidget):
    """Painel acoplável "Atividades": acompanhar o que roda enquanto usa outra sessão."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Atividades", parent)
        self.setObjectName("activity_dock")
        self.view = ActivityView()
        self.setWidget(self.view)

    def refresh(self) -> None:
        self.view.refresh()
