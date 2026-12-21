"""B3: proventos e eventos societários por empresa (ações e FIIs).

Endpoint público da página de cada empresa listada:
    sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall/GetListedSupplementCompany/{token}
    token = base64('{"issuingCompany":"PETR","language":"pt-br"}')

- ``stockDividends``: desdobramentos, grupamentos e bonificações, **histórico completo**.
  DESDOBRAMENTO/BONIFICACAO: fator em % → ações × (1 + fator/100); GRUPAMENTO: ações × fator.
- ``cashDividends``: dividendos, JCP e rendimentos (FII) em R$ por ação, **só ~12 meses**.
  Por isso a base guarda os eventos de forma acumulativa: o que a B3 tira do ar continua aqui.

``lastDatePrior`` é a "data com": o último pregão com direito. O ajuste vale até ela (inclusive).
"""

from __future__ import annotations

import base64
import json
from datetime import date, datetime

import numpy as np
import pandas as pd

from polinvest.data.download import InvalidContent

URL = "https://sistemaswebb3-listados.b3.com.br/listedCompaniesProxy/CompanyCall/GetListedSupplementCompany/{token}"

SPLIT_LABELS = {"DESDOBRAMENTO", "BONIFICACAO", "GRUPAMENTO"}
CASH_LABELS = {"DIVIDENDO", "JRS CAP PROPRIO", "RENDIMENTO", "AMORTIZACAO"}
COLUMNS = ["isin", "date_prior", "kind", "label", "value", "approved_on", "payment_date"]


def url(company: str) -> str:
    payload = json.dumps({"issuingCompany": company, "language": "pt-br"}, separators=(",", ":"))
    return URL.format(token=base64.b64encode(payload.encode()).decode())


def expect_json(content: bytes) -> None:
    if not content.lstrip().startswith((b"[", b"{")):
        raise InvalidContent(f"resposta não é JSON: {content[:60]!r}")


def _num(text: str | None) -> float | None:
    if not text:
        return None
    try:
        return float(text.replace(".", "").replace(",", "."))
    except ValueError:
        return None


def _day(text: str | None) -> date | None:
    if not text:
        return None
    try:
        return datetime.strptime(text.strip(), "%d/%m/%Y").date()
    except ValueError:
        return None


def split_multiplier(label: str, factor: float) -> float | None:
    """Quantas ações novas cada ação antiga vira (2.0 = desdobramento 1:2)."""
    if label == "GRUPAMENTO":
        return factor if factor > 0 else None
    if label in ("DESDOBRAMENTO", "BONIFICACAO"):
        return 1 + factor / 100
    return None


def parse(content: bytes) -> pd.DataFrame:
    data = json.loads(content)
    rows: list[dict[str, object]] = []
    for company in data if isinstance(data, list) else [data]:
        for ev in company.get("stockDividends") or []:
            label = (ev.get("label") or "").strip().upper()
            factor = _num(ev.get("factor"))
            mult = split_multiplier(label, factor) if factor is not None else None
            prior = _day(ev.get("lastDatePrior"))
            if mult and prior and mult != 1:
                rows.append({
                    "isin": ev.get("isinCode") or ev.get("assetIssued"), "date_prior": prior,
                    "kind": "split", "label": label, "value": mult,
                    "approved_on": _day(ev.get("approvedOn")), "payment_date": None,
                })  # fmt: skip
        for ev in company.get("cashDividends") or []:
            label = (ev.get("label") or "").strip().upper()
            rate = _num(ev.get("rate"))
            prior = _day(ev.get("lastDatePrior"))
            if label in CASH_LABELS and rate and rate > 0 and prior:
                rows.append({
                    "isin": ev.get("isinCode") or ev.get("assetIssued"), "date_prior": prior,
                    "kind": "cash", "label": label, "value": rate,
                    "approved_on": _day(ev.get("approvedOn")), "payment_date": _day(ev.get("paymentDate")),
                })  # fmt: skip
    df = pd.DataFrame(rows, columns=COLUMNS)
    return df.drop_duplicates(["isin", "date_prior", "kind", "label", "value"]).reset_index(
        drop=True
    )


CONFIRM_MIN = 1.3  # eventos menores (bonificações de 3%…) somem no ruído: aplicados sem checar
CONFIRM_TOL = 0.25


def split_confirmed(close: pd.Series, before: object, multiplier: float) -> bool:
    """O preço confirma o evento? Evita aplicar eventos listados que não mudaram a cotação
    (ex.: grupamento + desdobramento no mesmo ato, que a B3 lista só pela metade)."""
    if max(multiplier, 1 / multiplier) < CONFIRM_MIN:
        return True
    pos = int(np.asarray(before).sum())  # 1º pregão depois da data com
    if pos == 0 or pos >= len(close):
        return True
    prev = float(close.iloc[pos - 1])
    after = close.iloc[pos : pos + 3].to_numpy(dtype=float)  # tolera pregões ralos
    if prev <= 0:
        return True
    expected = 1 / multiplier
    return bool(np.any(np.abs(np.log(after / prev / expected)) < np.log(1 + CONFIRM_TOL)))


def adjust(prices: pd.DataFrame, events: pd.DataFrame, *, total_return: bool) -> pd.DataFrame:
    """Ajusta OHLC (índice = datas) para trás, no padrão de mercado.

    - eventos de ações: preços até a data com ÷ multiplicador (sempre);
    - proventos em dinheiro (``total_return``): preços até a data com × (1 − provento/fechamento
      da data com), o que equivale a reinvestir o provento no próprio ativo.
    """
    out = prices.copy()
    if out.empty or events.empty:
        return out
    cols = [c for c in ("open", "high", "low", "close", "avg") if c in out]
    factor = pd.Series(1.0, index=out.index)
    dates = out.index
    for ev in events.sort_values("date_prior").itertuples():
        prior = pd.Timestamp(ev.date_prior)
        mask = dates <= prior
        if not mask.any() or mask.all():
            continue  # anterior ao histórico, ou ainda sem pregão "ex" na base
        if ev.kind == "split":
            if split_confirmed(out["close"], mask, float(ev.value)):
                factor[mask] /= float(ev.value)
        elif total_return:
            close_prior = out["close"][mask].iloc[-1]  # fechamento da data com (ou último antes)
            if close_prior > 0 and float(ev.value) < close_prior:
                factor[mask] *= 1 - float(ev.value) / close_prior
    for c in cols:
        out[c] = out[c] * factor
    return out
