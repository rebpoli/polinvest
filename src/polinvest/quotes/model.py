from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True)
class Quote:
    """Último valor de um indicador. `value is None` indica erro/indisponível (ver `note`)."""

    key: str
    label: str
    source: str
    value: float | None = None
    change_pct: float | None = None  # variação do dia em %
    change_abs: float | None = None  # variação do dia em unidades do indicador
    timestamp: datetime | None = None  # horário da cotação (UTC)
    history: tuple[float, ...] = ()  # fechamentos recentes, mais antigo primeiro
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.value is not None

    def age_minutes(self, now: datetime | None = None) -> float | None:
        if self.timestamp is None:
            return None
        now = now or datetime.now(UTC)
        return (now - self.timestamp).total_seconds() / 60.0


def unavailable(key: str, label: str, source: str, note: str) -> Quote:
    return Quote(key=key, label=label, source=source, note=note)
