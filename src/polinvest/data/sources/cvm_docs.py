"""Regulamentos e anexos dos fundos na consulta pública da CVM (FundosWeb) e leitura das taxas.

A consulta pública (web.cvm.gov.br/app/fundosweb, sem login) dá, por CNPJ:
- a **classe de cotas** (fundos adaptados à RCVM 175) e os **anexos** dela, onde fica a seção de
  taxas na maioria dos fundos novos;
- o **fundo** e os **regulamentos** (vigente e anteriores); em fundos antigos ou de classe única,
  as taxas ficam no próprio regulamento.

Os documentos são PDF (às vezes .docx). O texto sai com ``pdftotext`` (poppler-utils) ou, sem ele, com ``pypdf`` e as taxas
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
import threading
import time
import unicodedata
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Any

import httpx

BASE = "https://web.cvm.gov.br/app/fundosweb/"
MAX_FEE = 10.0  # % a.a.; acima disso não é taxa anual sobre o PL

# Ritmo dos pedidos à CVM, comum a todos os leitores do processo. A consulta pública responde 429
# quando um endereço passa de ~2 pedidos/s (medido em 12/2026, janela de ~1 s): mais conexões não
# aceleram; o que acelera é não desperdiçar pedidos nem ficar parado à toa. O intervalo entre
# pedidos se ajusta sozinho: volta aos poucos para o mínimo a cada resposta boa e cresce a cada
# aviso. Um 429 (limite por segundo) pede só uma espera curta de todos; 5xx ou queda de conexão
# (a CVM com problema) pedem uma espera longa e um freio maior.
MAX_INFLIGHT = 6  # pedidos simultâneos no total (= conexões abertas no máximo)
PACE_MIN = 0.5  # s entre o início de dois pedidos (no total): nunca mais que 2 pedidos/s
PACE_MAX = 8.0  # nunca mais lento que isso
PACE_EASE = 0.95  # fator no intervalo a cada resposta boa (volta ao mínimo em ~10 respostas)
PACE_BRAKE = 1.5  # fator no intervalo a cada 429 (uma vez por episódio)
COOLDOWN = 1.5  # s que todos esperam depois de um 429 (cresce a cada nova tentativa)
OVERLOAD_BRAKE = 2.0  # fator no intervalo a cada 5xx ou queda de conexão
OVERLOAD_WAIT = 15.0  # s que todos esperam depois de um 5xx/queda (cresce a cada tentativa)
SLOW_S = 20.0  # resposta mais lenta que isso conta como sinal de carga (freio leve)
RETRIES = 4  # tentativas por pedido
BUSY = (429, 502, 503, 504)


class DocsError(Exception):
    pass


# --- ritmo e cliente ---------------------------------------------------------------------------
class Pacer:
    """Ritmo adaptativo comum a vários leitores: no máximo ``max_inflight`` pedidos ao mesmo
    tempo e um intervalo mínimo entre o início de dois pedidos, que se ajusta à resposta da CVM."""

    def __init__(self, interval: float = PACE_MIN, max_inflight: int = MAX_INFLIGHT) -> None:
        self.interval = interval
        self._slots = threading.BoundedSemaphore(max_inflight)
        self._lock = threading.Lock()
        self._next = 0.0
        self._braked = -1e9
        self.requests = 0
        self.busy_count = 0  # avisos de "ocupado" (429/5xx) e quedas de conexão

    @contextmanager
    def slot(self) -> Iterator[None]:
        with self._slots:
            with self._lock:
                now = time.monotonic()
                start = max(now, self._next)
                self._next = start + self.interval
                self.requests += 1
            if start > now:
                time.sleep(start - now)
            yield

    def ok(self, elapsed: float) -> None:
        with self._lock:
            if elapsed > SLOW_S:
                self.interval = min(PACE_MAX, self.interval * 1.25)
            else:
                self.interval = max(PACE_MIN, self.interval * PACE_EASE)

    def busy(self, attempt: int, *, overload: bool = False) -> None:
        """Aviso da CVM: 429 (``overload`` False) ou 5xx/queda de conexão (True)."""
        brake, wait = (OVERLOAD_BRAKE, OVERLOAD_WAIT) if overload else (PACE_BRAKE, COOLDOWN)
        with self._lock:
            now = time.monotonic()
            self.busy_count += 1
            # vários pedidos em voo recebem o mesmo aviso: freia uma vez só por episódio
            if now - self._braked > COOLDOWN:
                self.interval = min(PACE_MAX, self.interval * brake)
                self._braked = now
            self._next = max(self._next, now + wait * attempt)

    def rate(self) -> float:
        """Pedidos por segundo no ritmo atual."""
        return 1.0 / self.interval


def make_http() -> httpx.Client:
    """Um cliente HTTP (conexões reaproveitadas, uma sessão só) para todos os leitores."""
    return httpx.Client(
        timeout=httpx.Timeout(90, connect=20),
        headers={"User-Agent": "Mozilla/5.0 (polinvest; uso pessoal)"},
        limits=httpx.Limits(
            max_connections=MAX_INFLIGHT,
            max_keepalive_connections=MAX_INFLIGHT,
            keepalive_expiry=4,  # a CVM fecha a conexão parada em 5 s
        ),
    )


class CvmDocsClient:
    """Cliente mínimo da consulta pública. Pode ser usado por vários leitores ao mesmo tempo: o
    ritmo (``Pacer``) e as conexões são comuns."""

    def __init__(self, client: httpx.Client | None = None, pacer: Pacer | None = None) -> None:
        self.http = client or make_http()
        self.pacer = pacer or Pacer()

    def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        for attempt in range(1, RETRIES + 1):
            last = attempt == RETRIES
            with self.pacer.slot():
                t = time.monotonic()
                try:
                    resp = self.http.post(BASE + path, json=body)
                except httpx.TransportError:  # queda ou tempo esgotado: CVM sobrecarregada?
                    self.pacer.busy(attempt, overload=True)
                    if last:
                        raise
                    continue
                elapsed = time.monotonic() - t
            if resp.status_code not in BUSY:
                self.pacer.ok(elapsed)
                return resp
            # a CVM pediu calma: todos esperam e o ritmo cai
            self.pacer.busy(attempt, overload=resp.status_code != 429)
            if last:
                return resp
        raise AssertionError("inalcançável")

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
        return _content(resp)

    def download_regulation(self, fund: dict[str, Any], name: str) -> bytes:
        resp = self._post(
            "arquivo/download/regulamento/visualizacao",
            {"registroFundo": fund, "nomeArquivo": name},
        )
        return _content(resp)


def _content(resp: httpx.Response) -> bytes:
    """Arquivo baixado. 404 (listado mas fora do ar): vazio — o fundo fica "falhou" e só volta na
    revisão, em vez de dar erro e ser consultado de novo a cada rodada."""
    if resp.status_code == 404:
        return b""
    resp.raise_for_status()
    return resp.content


_SHARED: CvmDocsClient | None = None
_SHARED_LOCK = threading.Lock()


def shared_client() -> CvmDocsClient:
    """O cliente do processo: o robô (em todas as rodadas) e a consulta de um fundo só dividem o
    mesmo ritmo e as mesmas conexões, e o ritmo aprendido não se perde entre uma rodada e outra."""
    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = CvmDocsClient()
        return _SHARED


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
    """Anexo vigente da classe (se houver) e, se preciso, o regulamento vigente do fundo.

    ``known``: nomes de arquivo já lidos antes — se nada mudou, não baixa de novo (a lista de
    documentos é barata). Para poupar pedidos à CVM, o regulamento só é consultado quando o anexo
    não basta: não há anexo, as taxas dele não foram lidas por inteiro ou, numa revisão, o
    regulamento já fazia parte da leitura anterior. Se algum documento mudou, os dois são lidos
    de novo, para que a junção (anexo + regulamento) saia completa."""
    known = known or set()
    out = FundDocs(cnpj)
    cls = client.find_class(cnpj)
    fund_cnpj = cnpj
    ann_name = ""
    annex_text: str | None = None
    annex_enough = False
    if cls is not None:
        out.found = True
        fund_cnpj = str(cls.get("cnpjFundo") or cnpj)
        ann = _active(client.class_annexes(cls), "nomeArquivoAnexo")
        if ann is not None:
            ann_name = str(ann["nomeArquivoAnexo"])
            out.docs.append(("anexo", ann_name, str(ann.get("dataInicioVigencia") or "")[:10]))
            if ann_name in known:
                annex_enough = known == {ann_name}  # da outra vez o anexo bastou
            else:
                annex_text = to_text(client.download_annex(cls, ann_name))
                annex_enough = parse_fees(annex_text).status == "ok"
    reg_text: str | None = None
    if not annex_enough:
        fund = client.find_fund(fund_cnpj)
        if fund is not None:
            out.found = True
            reg = _active(client.regulations(fund), "nomeArquivoRegulamento")
            if reg is not None:
                name = str(reg["nomeArquivoRegulamento"])
                vig = str(reg.get("dataInicioVigencia") or "")[:10]
                out.docs.append(("regulamento", name, vig))
                if name not in known or annex_text is not None:
                    reg_text = to_text(client.download_regulation(fund, name))
    if reg_text is not None and annex_text is None and ann_name and cls is not None:
        annex_text = to_text(client.download_annex(cls, ann_name))  # mudou o regulamento
    out.texts = [t for t in (annex_text, reg_text) if t is not None]
    return out


# --- texto -----------------------------------------------------------------------------------
def pdftotext_available() -> bool:
    return shutil.which("pdftotext") is not None


def pdf_available() -> bool:
    """Há como ler PDF: ``pdftotext`` (poppler, melhor layout) ou ``pypdf`` (Python puro, vai
    junto no instalador do Windows)."""
    if pdftotext_available():
        return True
    try:
        import pypdf  # noqa: F401
    except ImportError:
        return False
    return True


def _pypdf_text(content: bytes) -> str:
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(content))
        pages = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text(extraction_mode="layout"))
            except Exception:  # página problemática: tenta o modo simples
                pages.append(page.extract_text() or "")
        return "\n\f".join(pages)
    except Exception:  # PDF corrompido/criptografado: sem texto
        return ""


def to_text(content: bytes) -> str:
    """PDF (pdftotext -layout, ou pypdf no Windows) ou DOCX (XML do Word) → texto. Vazio se não
    der para ler."""
    if content[:4] == b"%PDF":
        if not pdftotext_available():
            if not pdf_available():
                raise DocsError("sem leitor de PDF (instale poppler-utils ou pypdf)")
            return _pypdf_text(content)
        run = subprocess.run(
            ["pdftotext", "-layout", "-q", "-", "-"],
            input=content,
            capture_output=True,
            timeout=120,
            # Windows: sem isso cada PDF abre (e fecha) uma janela de terminal no app gráfico
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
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
