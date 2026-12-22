"""Apelidos curtos de fundos: o nome sem o "juridiquês" da CVM.

"TREND PÓS-FIXADO XP SEGUROS PREV FUNDO DE INVESTIMENTO EM COTAS RENDA FIXA RESPONSABILIDADE
LIMITADA" → "TREND PÓS-FIXADO". O nome completo continua na dica, nas anotações e na tela Fundos.
"""

from __future__ import annotations

import re

MAX_LEN = 32
# a partir da forma jurídica, o resto do nome é classe/regulamento
_LEGAL = re.compile(
    r"\s(?:FUNDO|FUNDOS|FDO|FIC|FICFI|FIF|FIFE|FIE|FI|FC|FIA|FIM|FIRF|FIDC|CLASSE|CL|CIC|SUBCLASSE|"
    r"RESP|RESPONSABILIDADE|MASTER|LTDA)\b.*$",
    re.IGNORECASE,
)
# distribuidor/plano que se repete em famílias inteiras (não distingue um fundo do outro)
_NOISE = re.compile(
    r"\b(?:XP\s+SEGUROS|XP\s+SEG|XP\s+VIDA\s+E\s+PREVID[EÊ]NCIA|SEGUROS|SEG|"
    r"PREVID[EÊ]NCI[AÁ]RI[OA]|PREVID[EÊ]NCIA|PREV|PGBL|VGBL)\b",
    re.IGNORECASE,
)


def fund_nickname(name: str) -> str:
    """Apelido curto do fundo (até ``MAX_LEN`` caracteres)."""
    full = re.sub(r"\s+", " ", str(name or "")).strip(" -–")
    full = re.sub(r"\s*\S*…$", "", full)  # rótulo já cortado: tira a palavra pela metade
    if not full:
        return ""
    s = _LEGAL.sub("", f" {full}").strip()
    s = _NOISE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -–·,")
    if len(s) < 3:  # nome era só forma jurídica: fica o começo do nome original
        s = full
    return s if len(s) <= MAX_LEN else s[: MAX_LEN - 1].rstrip() + "…"
