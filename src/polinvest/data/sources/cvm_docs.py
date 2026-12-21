"""Regulamentos e anexos dos fundos na consulta pública da CVM (FundosWeb) e leitura das taxas.

A consulta pública (web.cvm.gov.br/app/fundosweb, sem login) dá, por CNPJ:
- a **classe de cotas** (fundos adaptados à RCVM 175) e os **anexos** dela, onde fica a seção de
  taxas na maioria dos fundos novos;
- o **fundo** e os **regulamentos** (vigente e anteriores); em fundos antigos ou de classe única,
  as taxas ficam no próprio regulamento.

Os documentos são PDF (às vezes .docx). O texto sai com ``pdftotext`` (poppler-utils) e as taxas
são lidas **por código**, em camadas: tabelas ("Taxa de Gestão   0,36% a.a."), frases ("a taxa
global ... é de 1,30% ... ao ano"), quadros de duas colunas e "não serão cobradas taxas". O que o
código não resolver fica marcado com o trecho da seção de taxas, para revisão (ou um LLM) depois.

Pela RCVM 175, a **taxa máxima** de um fundo que investe em outros do mesmo grupo já **inclui** as
taxas dos fundos investidos ("já incluídas", "englobam", "consideram as taxas ... investidas").
Isso é lido em ``nested_included`` e usado para consolidar a taxa total sem contar duas vezes.
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import time
import unicodedata
import zipfile
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

BASE = "https://web.cvm.gov.br/app/fundosweb/"
PAUSE = 1.0  # segundos entre pedidos de cada leitor: a CVM é um serviço público, sem pressa
BACKOFF = 20.0  # espera (s) quando a CVM responde "ocupado" (429/5xx), crescente
MAX_FEE = 10.0  # % a.a.; acima disso não é taxa anual sobre o PL


class DocsError(Exception):
    pass


# --- cliente ---------------------------------------------------------------------------------
class CvmDocsClient:
    """Cliente mínimo da consulta pública. Uma pausa entre pedidos para não sobrecarregar."""

    def __init__(self, client: httpx.Client | None = None, pause: float = PAUSE) -> None:
        self.http = client or httpx.Client(
            timeout=90, headers={"User-Agent": "Mozilla/5.0 (polinvest; uso pessoal)"}
        )
        self.pause = pause
        self._last = 0.0

    def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        wait = self.pause - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(4):
            resp = self.http.post(BASE + path, json=body)
            self._last = time.monotonic()
            if resp.status_code not in (429, 502, 503, 504):
                return resp
            time.sleep(BACKOFF * (attempt + 1))  # a CVM pediu calma: espera mais a cada vez
        return resp

    def _json(self, path: str, body: dict[str, Any]) -> Any:
        resp = self._post(path, body)
        if resp.status_code == 400:
            return []
        resp.raise_for_status()
        return resp.json() if resp.content else []

    def find_class(self, cnpj: str) -> dict[str, Any] | None:
        rows = self._json(
            "classes/cotas/consultar/obter/registros/por/filtro",
            {"filtro": {"cnpjClasse": cnpj, "instituicaoAdministradora": {}}},
        )
        return rows[0] if rows else None

    def find_fund(self, cnpj: str) -> dict[str, Any] | None:
        rows = self._json(
            "fundos/consultar/obter/registros/por/filtro",
            {"filtro": {"numeroRegistro": cnpj, "instituicaoAdministradora": {}}},
        )
        return rows[0] if rows else None

    def class_annexes(self, cls: dict[str, Any]) -> list[dict[str, Any]]:
        rows = self._json("classes/cotas/anexo/obter/todos", {"idRegistroClasse": cls["id"]})
        return rows if isinstance(rows, list) else [rows]

    def regulations(self, fund: dict[str, Any]) -> list[dict[str, Any]]:
        rows = self._json("fundos/regulamento/obter/todos", {"registroFundo": fund})
        return rows if isinstance(rows, list) else [rows]

    def download_annex(self, cls: dict[str, Any], name: str) -> bytes:
        resp = self._post(
            "arquivo/download/anexo/classe/cotas/visualizacao",
            {"registroFundo": cls, "nomeArquivo": name},
        )
        resp.raise_for_status()
        return resp.content

    def download_regulation(self, fund: dict[str, Any], name: str) -> bytes:
        resp = self._post(
            "arquivo/download/regulamento/visualizacao",
            {"registroFundo": fund, "nomeArquivo": name},
        )
        resp.raise_for_status()
        return resp.content


def _active(rows: list[dict[str, Any]], name_key: str) -> dict[str, Any] | None:
    rows = [r for r in rows if isinstance(r, dict) and r.get(name_key)]
    if not rows:
        return None
    active = [r for r in rows if r.get("ativo")]
    pool = active or rows
    return max(pool, key=lambda r: str(r.get("dataInicioVigencia") or ""))


@dataclass
class FundDocs:
    """Documentos vigentes de um fundo (texto já extraído)."""

    cnpj: str
    docs: list[tuple[str, str, str]] = field(default_factory=list)  # (tipo, nome, vigência)
    texts: list[str] = field(default_factory=list)
    found: bool = False


def fetch_docs(client: CvmDocsClient, cnpj: str, known: set[str] | None = None) -> FundDocs:
    """Anexo vigente da classe (se houver) e regulamento vigente do fundo. ``known``: nomes de
    arquivo já lidos antes — se não mudaram, não baixa de novo (a lista de documentos é barata)."""
    out = FundDocs(cnpj)
    cls = client.find_class(cnpj)
    fund_cnpj = cnpj
    if cls is not None:
        out.found = True
        fund_cnpj = str(cls.get("cnpjFundo") or cnpj)
        ann = _active(client.class_annexes(cls), "nomeArquivoAnexo")
        if ann is not None:
            name = str(ann["nomeArquivoAnexo"])
            out.docs.append(("anexo", name, str(ann.get("dataInicioVigencia") or "")[:10]))
            if not known or name not in known:
                out.texts.append(to_text(client.download_annex(cls, name)))
    fund = client.find_fund(fund_cnpj)
    if fund is not None:
        out.found = True
        reg = _active(client.regulations(fund), "nomeArquivoRegulamento")
        if reg is not None:
            name = str(reg["nomeArquivoRegulamento"])
            out.docs.append(("regulamento", name, str(reg.get("dataInicioVigencia") or "")[:10]))
            if not known or name not in known:
                out.texts.append(to_text(client.download_regulation(fund, name)))
    return out


# --- texto -----------------------------------------------------------------------------------
def pdftotext_available() -> bool:
    return shutil.which("pdftotext") is not None


def to_text(content: bytes) -> str:
    """PDF (pdftotext -layout) ou DOCX (XML do Word) → texto. Vazio se não der para ler."""
    if content[:4] == b"%PDF":
        if not pdftotext_available():
            raise DocsError("pdftotext não encontrado (instale poppler-utils)")
        run = subprocess.run(
            ["pdftotext", "-layout", "-q", "-", "-"],
            input=content,
            capture_output=True,
            timeout=120,
        )
        return run.stdout.decode("utf-8", "replace")
    if content[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                xml = zf.read("word/document.xml").decode("utf-8", "replace")
        except (KeyError, zipfile.BadZipFile):
            return ""
        xml = re.sub(r"</w:p>", "\n", xml)
        xml = re.sub(r"<w:tab/>", "    ", xml)
        return re.sub(r"<[^>]+>", "", xml)
    return ""


# --- leitura das taxas -------------------------------------------------------------------------
@dataclass
class Fees:
    """Taxas lidas (% a.a.). ``None`` = não encontrada; 0 = o documento diz que não há."""

    adm: float | None = None
    adm_max: float | None = None
    gestao: float | None = None
    gestao_max: float | None = None
    distrib_max: float | None = None
    estrut: float | None = None  # estruturação de previdência
    global_: float | None = None
    global_max: float | None = None
    custodia_max: float | None = None
    performance: str = ""
    nested_included: bool = False  # a taxa máxima já inclui as dos fundos investidos
    status: str = "falhou"  # ok | parcial | falhou
    excerpt: str = ""  # trecho da seção de taxas (para conferir ou para um LLM)

    def total(self) -> float | None:
        """Taxa total anual da classe: global (ou a soma das partes)."""
        if self.global_ is not None:
            return self.global_
        if self.adm is None:
            return None  # só a máxima é conhecida: o total efetivo fica em aberto (ver total_max)
        parts = [self.adm, self.gestao, self.distrib_max, self.estrut]
        return round(sum(p for p in parts if p is not None), 6)

    def total_max(self) -> float | None:
        """Teto anual: global máxima (ou a soma das máximas)."""
        if self.global_max is not None:
            return self.global_max
        parts = [
            self.adm_max if self.adm_max is not None else self.adm,
            self.gestao_max if self.gestao_max is not None else self.gestao,
            self.distrib_max,
            self.estrut,
        ]
        if parts[0] is None and parts[1] is None:
            return None
        return round(sum(p for p in parts if p is not None), 6)

    def as_row(self) -> dict[str, Any]:
        row = asdict(self)
        row["global"] = row.pop("global_")
        row["total"], row["total_max"] = self.total(), self.total_max()
        if (
            row["total"] is not None
            and row["total_max"] is not None
            and row["total_max"] < row["total"]
        ):
            row["total_max"] = None  # teto menor que a taxa: leitura duvidosa, fica só a taxa
        return row


def _fold(s: str) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn"
    )


_NUM = r"(\d{1,2}(?:[.,]\d{1,6})?)\s*%"
_PER_YEAR = r"(?:\s*\([^)]{0,80}\))?\s*(?:a\.?\s?a\.?|ao ano|anual)"
# rótulo → campo; a ordem importa (mais específico primeiro). Texto já sem acentos e minúsculo.
LABELS: list[tuple[str, str]] = [
    (r"taxa\s+(?:global\s+maxima|maxima\s+global)", "global_max"),
    (r"total\s*\(?\s*taxa\s+global\s*\)?", "global_"),
    (r"taxa\s+global(?:\s+minima)?", "global_"),
    (r"taxa\s+maxima\s+de\s+administracao", "adm_max"),
    (r"taxa\s+de\s+administracao(?:\s+maxima)?", "adm"),
    (r"taxa\s+maxima\s+de\s+gestao", "gestao_max"),
    (r"taxa\s+de\s+gestao", "gestao"),
    (r"taxa\s+(?:maxima\s+)?de\s+distribuicao", "distrib_max"),
    (r"taxa\s+de\s+estruturacao[a-z\s,/]{0,90}(?:previdencia|pessoas)", "estrut"),
    (r"taxa\s+maxima\s+de\s+custodia", "custodia_max"),
]
_COLUMN_ONLY = [  # rótulos que só aparecem como cabeçalho de quadro (não viram taxa anual)
    (r"taxa\s+de\s+performance", "perf"),
    (r"taxa\s+de\s+ingresso\s+e/?\s*ou\s+saida", "ingresso"),
]
_TABLE_LABELS: list[tuple[str, str]] = [
    (r"total\s*\(?\s*taxa\s+global\s*\)?", "global_"),
    (r"taxa\s+global", "global_"),
    (r"(?:taxa\s+(?:maxima\s+)?de\s+)?administracao", "adm"),
    (r"(?:taxa\s+(?:maxima\s+)?de\s+)?gestao", "gestao"),
    (r"(?:taxa\s+)?maxima\s+de\s+distribuicao|distribuicao", "distrib_max"),
    (r"(?:taxa\s+de\s+)?estruturacao", "estrut"),
]
_NESTED = re.compile(
    r"(ja\s+incluid[ao]s|englob(?:a|am)|consideram?\s+as\s+respectivas\s+taxas|compreende)"
    r"[^.]{0,260}?investid",
)
_NONE = re.compile(
    r"nao\s+(?:serao|sera|e|sao)\s+cobrad[ao]s?\s+(?:as\s+)?taxas?\s+de\s+administracao"
    r"|nao\s+possui\s+taxa\s+de\s+administracao"
    r"|nao\s+(?:ha|havera)\s+(?:cobranca\s+de\s+)?taxa\s+(?:global|de\s+administracao)"
)
_SECTION = re.compile(
    r"(remuneracao|das\s+taxas|taxas\s+e\s+outros\s+encargos|taxa\s+global|taxa\s+de\s+administracao)"
)


def _value(raw: str) -> float | None:
    v = float(raw.replace(",", "."))
    return v if 0 <= v <= MAX_FEE else None


def _set(fees: Fees, key: str, value: float | None, *, override: bool = False) -> None:
    if value is None:
        return
    if override or getattr(fees, key) is None:
        setattr(fees, key, value)


def _section(text: str) -> str:
    """Janela do texto com mais menções a taxas em % a.a. (a seção de remuneração do anexo)."""
    lines = text.splitlines()
    folded = [_fold(x) for x in lines]
    best, best_score = (0, 0), -1
    for i, line in enumerate(folded):
        if not _SECTION.search(line):
            continue
        window = " ".join(folded[i : i + 45])
        score = len(re.findall(_NUM + _PER_YEAR, window)) * 3 + window.count("taxa")
        score += 4 * bool(_NONE.search(window))
        if score > best_score:
            best, best_score = (i, min(len(lines), i + 45)), score
    if best_score <= 0:
        return ""
    return "\n".join(lines[best[0] : best[1]])


def _tables(lines: list[str], fees: Fees) -> None:
    """Linha de tabela: rótulo seguido do valor na mesma linha ("Taxa de Gestão   0,36% a.a.")."""
    for line in lines:
        f = _fold(line).strip()
        for pattern, key in _TABLE_LABELS:
            m = re.match(rf"({pattern})\s{{2,}}(?:[a-z ]{{0,12}}\s)?{_NUM}", f)
            if m:
                _set(fees, key, _value(m.group(m.lastindex or 1)))
                break
            if re.match(rf"({pattern})\s{{2,}}(?:n/?a|nao\s+ha|isento|zero)\b", f):
                _set(fees, key, 0.0)
                break


def _columns(lines: list[str], fees: Fees) -> None:
    """Quadro de duas colunas (modelo de vários administradores): uma linha com 1–2 rótulos e,
    nas linhas seguintes, os valores alinhados embaixo de cada rótulo."""
    folded = [_fold(x) for x in lines]
    i = 0
    while i < len(folded):
        heads: list[tuple[int, int, str]] = []
        for pattern, key in LABELS + _COLUMN_ONLY:
            for m in re.finditer(pattern, folded[i]):
                if all(not (a <= m.start() < b) for a, b, _k in heads):
                    heads.append((m.start(), m.end(), key))
        rest = folded[i]
        for a, b, _k in sorted(heads, reverse=True):
            rest = rest[:a] + " " * (b - a) + rest[b:]
        # cabeçalho de quadro: só rótulos na linha (nada de frase em volta)
        if not heads or re.sub(r"[\s|:]+", "", rest):
            i += 1
            continue
        heads.sort()
        centers = [((a + b) / 2, key) for a, b, key in heads]
        j = i + 1
        while j < len(folded) and j <= i + 8:
            line = folded[j]
            if any(re.search(p, line) for p, _k in LABELS[:-1]) and "%" not in line:
                break
            for m in re.finditer(r"(maxima|minima)?:?\s*" + _NUM, line):
                pos = m.start(2)
                key = min(centers, key=lambda c: abs(c[0] - pos))[1]
                val = _value(m.group(2))
                if m.group(1) == "minima" or key == "ingresso":
                    continue
                if key == "perf":
                    fees.performance = fees.performance or f"{m.group(2)}% do que exceder o índice"
                    continue
                if m.group(1) == "maxima" and key in ("adm", "gestao", "global_"):
                    key = {"adm": "adm_max", "gestao": "gestao_max", "global_": "global_max"}[key]
                _set(fees, key, val)
            for m in re.finditer(r"\bn/a\b|\bnao\s+ha\b", line):
                key = min(centers, key=lambda c: abs(c[0] - m.start()))[1]
                if key == "perf":
                    fees.performance = fees.performance or "não há"
                elif key != "ingresso":
                    _set(fees, key, 0.0)
            j += 1
        i = j if j > i + 1 else i + 1


def _sentences(flat: str, fees: Fees) -> None:
    """Frases: "a taxa global ... é de 1,30% (...) ao ano", "será zero, podendo chegar a 0,5%"."""
    for pattern, key in LABELS:
        rx = re.compile(
            rf"{pattern}(?:(?!\btaxa\b)[^%]){{0,220}}?(?:\be\b|\bsera\b|\bde\b|:)\s*(?:de\s+)?{_NUM}{_PER_YEAR}"
        )
        for m in rx.finditer(flat):
            _set(fees, key, _value(m.group(m.lastindex or 1)))
        zero = re.compile(
            rf"{pattern}(?:(?!\btaxa\b)[^%]){{0,120}}?\b(?:e|sera)\s+(?:de\s+)?zero\b"
        )
        if zero.search(flat):
            _set(fees, key, 0.0)
        # "será zero, podendo chegar a 0,5% ao ano (“Taxa Máxima Global”)"
        cap = re.compile(rf"{pattern}[^%]{{0,160}}?podendo\s+chegar\s+a\s+{_NUM}{_PER_YEAR}")
        for m in cap.finditer(flat):
            mx = {"global_": "global_max", "adm": "adm_max", "gestao": "gestao_max"}.get(key)
            if mx:
                _set(fees, mx, _value(m.group(m.lastindex or 1)))


def parse_fees(text: str) -> Fees:
    """Lê as taxas do texto de um anexo ou regulamento."""
    fees = Fees()
    section = _section(text)
    if not section:
        return fees
    fees.excerpt = section[:4000]
    lines = section.splitlines()
    flat = re.sub(r"\s+", " ", _fold(section))
    _tables(lines, fees)
    _columns(lines, fees)
    _sentences(flat, fees)
    # "a taxa global da subclasse, bem como a taxa máxima global, é de 1,30%": vale para as duas
    for base, mx, words in (("global_", "global_max", "global"), ("adm", "adm_max", "de administracao"),
                            ("gestao", "gestao_max", "de gestao")):  # fmt: skip
        if re.search(rf"taxa\s+{words}[^.%]{{0,80}}bem\s+como\s+a\s+taxa\s+maxima", flat):
            _set(fees, base, getattr(fees, mx))
    if _NONE.search(flat):
        for key in ("adm", "gestao"):
            _set(fees, key, 0.0)
        if re.search(r"taxas?\s+de\s+administracao,\s+gestao,\s+distribuicao", flat):
            _set(fees, "distrib_max", 0.0)
    if re.search(
        r"nao\s+(?:cobra|ha|havera|possui)[^.]{0,40}taxa\s+de\s+performance|taxa\s+de\s+performance\s*:?\s*(?:n/a|nao\s+ha)",
        flat,
    ):
        fees.performance = "não há"
    else:
        m = re.search(
            r"taxa\s+de\s+performance(?:(?!\btaxa\b)[^.]){0,200}?(\d{1,2}(?:[.,]\d+)?)\s*%", flat
        )
        if m:
            fees.performance = m.group(1).replace(".", ",") + "% do que exceder o índice"
    fees.nested_included = bool(_NESTED.search(flat))
    # taxa global = mínima e taxa máxima global sem valor: o teto não é conhecido
    if fees.total() is not None:
        fees.status = "ok"
    elif any(v is not None for v in (fees.adm_max, fees.gestao_max, fees.global_max)):
        fees.status = "parcial"
    return fees


def merge(parsed: list[Fees]) -> Fees:
    """Anexo da classe tem prioridade; o regulamento completa o que faltar."""
    if not parsed:
        return Fees()
    out = Fees()
    for f in parsed:
        for key in (
            "adm", "adm_max", "gestao", "gestao_max", "distrib_max", "estrut", "global_",
            "global_max", "custodia_max",
        ):  # fmt: skip
            _set(out, key, getattr(f, key))
        out.performance = out.performance or f.performance
        out.nested_included = out.nested_included or f.nested_included
        if not out.excerpt and f.excerpt:
            out.excerpt = f.excerpt
    best = {"ok": 2, "parcial": 1, "falhou": 0}
    out.status = max((f.status for f in parsed), key=lambda s: best[s])
    if out.total() is not None:
        out.status = "ok"
    return out
