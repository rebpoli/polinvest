"""Execução de tarefas longas fora da thread da interface."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal


class JobSignals(QObject):
    progress = Signal(str)
    done = Signal(object)
    failed = Signal(str)


class Job(QRunnable):
    """Roda `fn(progress)` numa thread do pool; resultados voltam por sinais (thread da GUI)."""

    def __init__(self, fn: Callable[[Callable[[str], None]], Any]) -> None:
        super().__init__()
        self.signals = JobSignals()
        self._fn = fn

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
    job.signals.done.connect(lambda _: _alive.discard(job))
    job.signals.failed.connect(lambda _: _alive.discard(job))
    QThreadPool.globalInstance().start(job)
    return job
