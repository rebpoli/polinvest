"""Execução de tarefas longas fora da thread da interface."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class JobSignals(QObject):
    progress = Signal(str)
    done = Signal(object)
    failed = Signal(str)


class Activity(QObject):
    """Tarefas em segundo plano em andamento (para o sinalizador da barra de status)."""

    changed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.labels: dict[int, str] = {}

    def begin(self, token: int, label: str) -> None:
        self.labels[token] = label
        self.changed.emit()

    def end(self, token: int) -> None:
        if self.labels.pop(token, None) is not None:
            self.changed.emit()

    def running(self) -> list[str]:
        return list(self.labels.values())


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
        self, fn: Callable[[Callable[[str], None]], Any], label: str = "processando"
    ) -> None:
        super().__init__()
        self.signals = JobSignals()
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
    _alive.add(job)
    token = id(job)
    act = activity()
    act.begin(token, job.label)

    def finished(_r: object) -> None:
        _alive.discard(job)
        act.end(token)

    job.signals.done.connect(finished)
    job.signals.failed.connect(finished)
    QThreadPool.globalInstance().start(job)
    return job
