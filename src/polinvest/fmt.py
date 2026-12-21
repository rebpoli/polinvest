"""Formatação de números no padrão brasileiro."""

from __future__ import annotations

from datetime import datetime


def when(ts: datetime | None, *, date_only: bool = False) -> str:
    """Horário local da cotação; séries diárias (ex.: BCB) mostram só a data de referência."""
    if ts is None:
        return ""
    if date_only:
        return ts.strftime("%d/%m/%Y")
    return ts.astimezone().strftime("%d/%m %H:%M")


def num(value: float, decimals: int = 2) -> str:
    """1234567.891 → '1.234.567,89'."""
    s = f"{value:,.{decimals}f}"
    return s.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def signed_pct(value: float, decimals: int = 2) -> str:
    value = round(value, decimals) + 0.0  # evita "-0,00"
    sign = "+" if value > 0 else ""
    return f"{sign}{num(value, decimals)}%"


def signed(value: float, decimals: int = 2) -> str:
    value = round(value, decimals) + 0.0  # evita "-0,00"
    sign = "+" if value > 0 else ""
    return f"{sign}{num(value, decimals)}"


def change(pct: float | None, absolute: float | None, *, is_rate: bool = False) -> str:
    """Variação do dia: em % para preços; em pontos percentuais (p.p.) para taxas."""
    if is_rate:
        return f"{signed(absolute)} p.p." if absolute is not None else ""
    if pct is not None:
        return signed_pct(pct)
    return signed(absolute) if absolute is not None else ""
