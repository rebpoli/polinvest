"""Execução de tarefas longas fora da thread da interface."""

from __future__ import annotations

import gc
import threading
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QCoreApplication, QObject, QRunnable, QThreadPool, QTimer, Signal


class JobSignals(QObject):
    progress = Signal(str)
    done = Signal(object)
    failed = Signal(str)


class Activity(QObject):
    """Tarefas em segundo plano: as que estão rodando (com a última mensagem de cada uma) e um
    registro com hora do que elas informam, para o painel Atividades e a barra de status.
    Tarefas rápidas e mudas (ex.: cotações a cada minuto) não poluem o registro."""

    changed = Signal()
    logged = Signal(str)
    QUIET_S = 3.0  # tarefa sem mensagens que termina antes disso não entra no registro

    def __init__(self) -> None:
        super().__init__()
        self.labels: dict[int, str] = {}
        self.started: dict[int, float] = {}
        self.last: dict[int, str] = {}
        self.log: deque[str] = deque(maxlen=5000)
        self._announced: set[int] = set()
        self.log_file: Path | None = None

    def begin(self, token: int, label: str) -> None:
        self.labels[token] = label
        self.started[token] = time.monotonic()
        self.changed.emit()

    def note(self, token: int, text: str) -> None:
        if (
            token not in self.labels
            or not text
            or text.startswith("\x00")
            or text == self.last.get(token)
        ):
            return
        self.last[token] = text
        self._announce(token)
        self._write(f"   {text}")
        self.changed.emit()

    def end(self, token: int, error: str = "") -> None:
        label = self.labels.pop(token, None)
        if label is None:
            return
        secs = time.monotonic() - self.started.pop(token, time.monotonic())
        self.last.pop(token, None)
        if token in self._announced or secs >= self.QUIET_S or error:
            self._announce(token, label)
            took = duration(secs)
            self._write(f"✗ {label}: falhou após {took} — {error}" if error
                        else f"✓ {label}: terminou em {took}")  # fmt: skip
        self._announced.discard(token)
        self.changed.emit()

    def running(self) -> list[str]:
        return list(self.labels.values())

    def details(self) -> list[tuple[str, float, str]]:
        """(tarefa, segundos rodando, última mensagem) das que estão em andamento."""
        now = time.monotonic()
        return [
            (lb, now - self.started.get(t, now), self.last.get(t, ""))
            for t, lb in self.labels.items()
        ]

    def _announce(self, token: int, label: str | None = None) -> None:
        if token not in self._announced:
            self._announced.add(token)
            self._write(f"▶ {label or self.labels.get(token, '')}")

    def _write(self, line: str) -> None:
        stamped = f"{datetime.now():%d/%m %H:%M:%S}  {line}"
        self.log.append(stamped)
        self.logged.emit(stamped)
        if self.log_file is not None:
            try:
                with self.log_file.open("a", encoding="utf-8") as fh:
                    fh.write(stamped + "\n")
            except OSError:
                self.log_file = None


def duration(secs: float) -> str:
    secs = int(secs)
    if secs < 60:
        return f"{secs} s"
    if secs < 3600:
        return f"{secs // 60} min {secs % 60:02d} s"
    return f"{secs // 3600} h {secs % 3600 // 60:02d} min"


_activity: Activity | None = None


def activity() -> Activity:
    global _activity
    if _activity is None:
        _activity = Activity()
    return _activity


class Job(QRunnable):
    """Roda `fn(progress)` numa thread do pool; resultados voltam por sinais (thread da GUI).
    `label` descreve o trabalho no sinalizador de status (ex.: "carregando BOVA11")."""

    def __init__(
        self,
        fn: Callable[[Callable[[str], None]], Any],
        label: str = "processando",
        owner: QObject | None = None,
    ) -> None:
        super().__init__()
        # com dono, os sinais morrem junto com ele: resposta de tela já fechada é descartada
        self.signals = JobSignals(owner)
        self._fn = fn
        self.label = label

    def run(self) -> None:
        try:
            try:
                result = self._fn(self.signals.progress.emit)
            except Exception as exc:
                self.signals.failed.emit(f"{type(exc).__name__}: {exc}")
            else:
                self.signals.done.emit(result)
        except RuntimeError:
            # a janela que pediu o trabalho foi fechada antes do fim: resultado descartado
            _alive.discard(self)


_alive: set[Job] = set()


def start(job: Job) -> Job:
    """Inicia o job mantendo uma referência até ele terminar."""
    collect_garbage_in_gui_thread()
    _alive.add(job)
    token = id(job)
    act = activity()
    act.begin(token, job.label)

    def finished(_r: object) -> None:
        _alive.discard(job)
        act.end(token)

    def failed(message: str) -> None:
        _alive.discard(job)
        act.end(token, message)

    job.signals.progress.connect(lambda text: act.note(token, text))
    job.signals.done.connect(finished)
    job.signals.failed.connect(failed)
    QThreadPool.globalInstance().start(job)
    return job


def wait_all(timeout_ms: int = 5000) -> bool:
    """Espera as tarefas em segundo plano terminarem (até ``timeout_ms``); True se terminaram.
    Usado ao fechar o app e entre testes, para nenhuma tarefa sobreviver à tela que a pediu."""
    return QThreadPool.globalInstance().waitForDone(timeout_ms)


class _GuiGarbageCollector(QObject):
    """Coleta de lixo cíclica só na thread da interface.

    O coletor automático do Python roda na thread que estiver alocando quando o limiar estoura,
    e isso inclui as threads do pool. Se ali ele recolhe um ciclo com objetos do Qt (janela
    fechada, itens do pyqtgraph…), o PySide destrói o QObject fora da thread da interface:
    o destrutor trava um mutex de sinais do Qt e pede o GIL, enquanto a thread da interface,
    com o GIL, espera o mesmo mutex — impasse, o app congela. Por isso o coletor automático
    é desligado e a coleta é feita aqui, num timer da thread da interface, com os mesmos
    limiares por geração (a mesma solução do ``GarbageCollector`` do pyqtgraph)."""

    def __init__(self, app: QCoreApplication, interval_ms: int = 1000) -> None:
        super().__init__(app)
        self.threshold = gc.get_threshold()
        gc.disable()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.check)
        self.timer.start(interval_ms)

    def check(self) -> None:
        if not self.threshold[0]:
            return
        g0, g1, g2 = gc.get_count()
        if g0 > self.threshold[0]:
            gc.collect(0)
            if g1 > self.threshold[1]:
                gc.collect(1)
                if g2 > self.threshold[2]:
                    gc.collect(2)


_collector: _GuiGarbageCollector | None = None
_collector_app: QCoreApplication | None = None


def collect_garbage_in_gui_thread() -> None:
    """Liga (uma vez) a coleta de lixo só na thread da interface; chame da thread da interface
    antes de pôr código Python para rodar em outras threads (ver ``_GuiGarbageCollector``)."""
    global _collector, _collector_app
    app = QCoreApplication.instance()
    if app is None or threading.current_thread() is not threading.main_thread():
        return
    if _collector is None or _collector_app is not app:
        _collector, _collector_app = _GuiGarbageCollector(app), app
