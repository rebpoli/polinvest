"""Orquestração da atualização: baixar → arquivar → normalizar → validar."""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable, Collection, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from polinvest.data.catalog import SERIES, SeriesSpec
from polinvest.data.derived import DERIVED
from polinvest.data.download import Downloader, NotFound
from polinvest.data.maintenance import prune_raw, thin_daily
from polinvest.data.sources import anbima, b3, b3_events, bcb, cotahist, cvm, cvm_docs, tesouro
from polinvest.data.store import DataStore
from polinvest.data.validate import validate

Progress = Callable[[str], None]


@dataclass(frozen=True)
class UpdateResult:
    series_id: str
    new_rows: int
    total_rows: int
    last_date: date | None
    errors: int
    warnings: int
    failure: str = ""


FETCHERS = {"bcb": bcb.fetch, "b3": b3.fetch, "anbima": anbima.fetch}

# Conjuntos que não são uma série única (tabelas próprias)
DATASETS = {
    "TESOURO": "Tesouro Direto (taxas e preços)",
    "COTAHIST": "B3 COTAHIST (OHLC diário de todos os ativos à vista)",
    "OHLC": "OHLC diário dos indicadores do painel (Bitstamp, Yahoo)",
    "PROVENTOS": "B3 proventos e eventos (desdobramentos, grupamentos, dividendos)",
    "FUNDOS": "CVM fundos de investimento (cotas diárias, cadastro, lâminas)",
}


def scopes() -> dict[str, list[str] | None]:
    """Escopos do botão "Atualizar dados" (None = tudo)."""
    return {
        "Tudo": None,
        "Juros, inflação e câmbio (BCB, ANBIMA, Tesouro)": [*SERIES, "TESOURO"],
        "Ações e ETFs da B3 (cotações)": ["COTAHIST"],
        "Proventos e desdobramentos da B3": ["PROVENTOS"],
        "Indicadores do painel (cripto, Yahoo)": ["OHLC"],
        "Fundos de investimento (CVM)": ["FUNDOS"],
    }


REGISTRY_REFRESH_DAYS = 7
LAMINA_MONTHS = 24  # lâminas são reenviadas quando mudam: 2 anos cobrem todos os fundos ativos
RECENT_MONTHS = 2
CDA_MONTHS = 9  # carteiras: 9 meses publicados (sigilo de até 6 meses + atraso de publicação)
CDA_LOOKBACK = 12  # a CDA sai com 1–3 meses de atraso; procura até 12 meses para trás
# a CVM republica o mês quando vence o sigilo (até ~6 meses): enquanto o mês tem menos de
# CDA_SECRECY_DAYS, baixa de novo uma vez por mês (os 2 mais novos, toda semana)
CDA_SECRECY_DAYS = 215
CDA_RECHECK_DAYS = 30
EXTRATO_YEARS = 4  # cada fundo entrega o extrato uma vez por ano, em meses diferentes
# muda quando o critério de leitura do informe diário muda: força reprocessar (da cópia local)
DAILY_VERSION = "CVM_D2"


def _archived(dl: Downloader, source: str, name: str) -> Path | None:
    """Cópia mais recente de um arquivo já baixado (raw/<fonte>/<ano>/<nome>_<sha>)."""
    stem = name.replace("/", "_")
    found = sorted(dl.raw_dir.glob(f"{source}/*/{stem}_*"), key=lambda p: p.stat().st_mtime)
    if not found:
        return None  # arquivos mensais recentes da CVM ainda mudam: baixa de novo
    with contextlib.suppress(OSError):
        os.utime(found[-1])  # "usado agora": a limpeza só apaga o que ficou 7 dias sem uso
    return found[-1]


def update_funds(
    store: DataStore,
    dl: Downloader,
    today: date,
    *,
    first_year: int,
    progress: Progress | None = None,
) -> UpdateResult:
    say = progress or (lambda _m: None)
    # 1) cadastro (semanal)
    if not store.b3_file_recent("CVM_CADASTRO", today - timedelta(days=REGISTRY_REFRESH_DAYS)):
        say("Fundos: baixando cadastro da CVM…")
        with store.released():
            reg = dl.get(
                "cvm", cvm.REGISTRY_URL, name="registro_fundo_classe.zip", check=cvm.expect_zip
            )
            legacy = dl.get("cvm", cvm.LEGACY_URL, name="cad_fi.csv", check=cvm.expect_csv)
            registry = cvm.parse_registry(reg.content, legacy.content)
        store.record_raw(reg)
        store.record_raw(legacy)
        store.replace_fund_registry(registry)
        store.mark_b3_file("CVM_CADASTRO", len(registry))
    # 1b) histórico do cadastro: taxa dos fundos que saíram do cad_fi (semanal, ~19 MB)
    if not store.b3_file_recent("CVM_CAD_HIST", today - timedelta(days=REGISTRY_REFRESH_DAYS)):
        say("Fundos: baixando histórico do cadastro (taxas)…")
        try:
            with store.released():
                hist = dl.get("cvm", cvm.HISTORY_URL, name="cad_fi_hist.zip", check=cvm.expect_zip)
                fees = cvm.parse_fee_history(hist.content)
            store.record_raw(hist)
            store.replace_fund_fee_hist(fees)
            store.mark_b3_file("CVM_CAD_HIST", len(fees))
        except Exception as exc:  # fonte complementar: falhar aqui não impede o resto
            say(f"Fundos: histórico do cadastro indisponível ({exc})")
    # 2) lâminas dos últimos 24 meses (a mais recente de cada fundo)
    months = cvm.months_between(date(today.year - 2, today.month, 1), today)[-LAMINA_MONTHS:]
    for i, (y, m) in enumerate(months):
        name = f"CVM_LAM_{y}{m:02d}"
        recent = i >= len(months) - RECENT_MONTHS
        if store.b3_file_done(name) and not recent:
            continue
        try:
            raw = dl.get(
                "cvm", cvm.lamina_url(y, m), name=f"lamina_fi_{y}{m:02d}.zip", check=cvm.expect_zip
            )
        except NotFound:
            continue
        store.record_raw(raw)
        lam = cvm.parse_lamina(raw.content)
        store.upsert_fund_lamina(lam)
        store.mark_b3_file(name, len(lam))
    # 3) informe diário: anuais até 2020, mensais depois
    new = 0
    periods: list[tuple[int, int | None]] = [
        (y, None) for y in range(first_year, cvm.MONTHLY_SINCE)
    ]
    periods += [
        (y, m) for y, m in cvm.months_between(date(max(first_year, cvm.MONTHLY_SINCE), 1, 1), today)
    ]
    keep = store.fund_prev_ids()
    hot = {f.removeprefix("FI:") for f in _user_funds(store.path.parent)}
    for i, (yy, mm) in enumerate(periods):
        tag = f"{yy}" + (f"{mm:02d}" if mm else "")
        name = f"{DAILY_VERSION}_{tag}"
        recent = mm is not None and i >= len(periods) - RECENT_MONTHS
        if store.b3_file_done(name) and not recent:
            continue
        label = f"{mm:02d}/{yy}" if mm else f"{yy}"
        fname = f"inf_diario_fi_{tag}.zip"
        cached = None if recent else _archived(dl, "cvm", fname)
        say(f"Fundos: informe diário {label}" + (" (cópia local)…" if cached else "…"))
        try:
            with store.released():
                if cached is not None:
                    frame = cvm.parse_daily(cached.read_bytes(), keep)
                else:
                    raw = dl.get("cvm", cvm.daily_url(yy, mm), name=fname, check=cvm.expect_zip)
                    frame = cvm.parse_daily(raw.content, keep)
        except NotFound:
            continue  # mês ainda não publicado
        if cached is None:
            store.record_raw(raw)
        frame = thin_daily(frame, today, hot)  # base pequena: diário só dos últimos ~5 anos
        new += store.ingest_funds_daily(name, frame)
    # 4) extrato anual (prazo de resgate, taxas, condomínio): últimos 4 anos; os 2 mais novos semanalmente
    for yy in range(today.year - EXTRATO_YEARS + 1, today.year + 1):
        ename = f"CVM_EXT_{yy}"
        fresh = yy >= today.year - 1
        if store.b3_file_done(ename) and not (
            fresh and not store.b3_file_recent(ename, today - timedelta(days=REGISTRY_REFRESH_DAYS))
        ):
            continue
        say(f"Fundos: extrato anual {yy} (prazos de resgate e taxas)…")
        try:
            with store.released():
                raw = dl.get(
                    "cvm", cvm.extrato_url(yy), name=f"extrato_fi_{yy}.csv", check=cvm.expect_csv
                )
                ext = cvm.parse_extrato(raw.content)
        except NotFound:
            continue
        store.record_raw(raw)
        store.upsert_fund_extrato(ext)
        store.mark_b3_file(ename, len(ext))
    # 5) carteiras (CDA): últimos meses publicados; abre fundos que investem em fundos
    update_fund_portfolios(store, dl, today, say)
    say("Fundos: calculando retornos, volatilidade e pior queda…")
    n = store.compute_fund_stats()
    say("Fundos: análise de estilo e índice de comparação…")
    store.compute_fund_style()
    # 6) taxas lidas dos regulamentos: o arquivo publicado (o robô roda à parte, ~12 h); a
    # atualização não consulta a CVM fundo a fundo; isso só na tela Fundos, sob demanda
    update_regulation_pack(store, dl, say)
    say("Fundos: taxa total (própria + fundos investidos)…")
    store.compute_fee_total()
    say("Fundos: classificação efetiva (tipo, risco, liquidez) e estrelas…")
    store.rate_funds()
    say(f"Fundos: {n} fundos ativos com estatísticas")
    return UpdateResult("FUNDOS", new, store.fund_rows(), store.fund_last_date(), 0, 0)


REG_BUDGET_S = 600  # robô de regulamentos: até 10 min por atualização (continua na próxima)
REG_BATCH = 1200  # fundos considerados por vez (os que faltam vêm na próxima atualização)
SAVE_EVERY = 8  # grava a cada 8 fundos lidos ou SAVE_EVERY_S (ao fechar, perde no máximo isso)
SAVE_EVERY_S = 15.0
# Leitores em paralelo. Não é o ritmo: os pedidos à CVM passam por um ritmo comum e adaptativo
# (cvm_docs.Pacer, no máximo cvm_docs.MAX_INFLIGHT ao mesmo tempo); os leitores a mais só cobrem
# a espera pela rede e o tempo do pdftotext, que roda fora da vez de pedir.
REG_WORKERS = 6


@dataclass
class RegResult:
    cnpj: str
    docs: cvm_docs.FundDocs
    fees: cvm_docs.Fees | None
    status: str


def read_regulation(client: cvm_docs.CvmDocsClient, cnpj: str, known: set[str]) -> RegResult:
    """Parte sem banco (rede + leitura do PDF): pode rodar em paralelo."""
    docs = cvm_docs.fetch_docs(client, cnpj, known)
    names = {n for _k, n, _v in docs.docs}
    if docs.docs and names <= known and not docs.texts:
        return RegResult(cnpj, docs, None, "igual")
    if not docs.found:
        return RegResult(cnpj, docs, cvm_docs.Fees(status="não achado"), "não achado")
    fees = cvm_docs.merge([cvm_docs.parse_fees(t) for t in docs.texts])
    return RegResult(cnpj, docs, fees, fees.status)


def _fmt_cnpj(c: str) -> str:
    return f"{c[:2]}.{c[2:5]}.{c[5:8]}/{c[8:12]}-{c[12:14]}" if len(c) == 14 else c


def _reg_outcome(r: RegResult) -> str:
    """Resumo legível do que o robô achou num fundo (para o registro de atividades)."""
    if r.status in ("igual", "não achado"):
        return "documentos iguais aos já lidos" if r.status == "igual" else "não achado na CVM"
    f = r.fees
    if f is None or r.status == "falhou":
        return "baixado, taxas não lidas (fica para revisão)"

    def pc(v: float | None) -> str:
        return f"{v:.2f}%".replace(".", ",")

    parts = []
    if f.total() is not None:
        parts.append(f"taxa {pc(f.total())} a.a.")
    if f.total_max() is not None and f.total_max() != f.total():
        parts.append(f"máx. {pc(f.total_max())}")
    if f.nested_included:
        parts.append("inclui a dos fundos investidos")
    if f.performance:
        parts.append(f"performance: {f.performance}")
    return f"{r.status} — " + (", ".join(parts) or "sem números")


def save_regulation(store: DataStore, r: RegResult) -> None:
    docs = r.docs.docs if r.docs.found else []
    store.save_regdoc(r.cnpj, r.docs.found, docs, r.fees.as_row() if r.fees else None)


def fetch_fund_regulation(
    store: DataStore, fund_id: str, client: cvm_docs.CvmDocsClient | None = None
) -> str:
    """Consulta a CVM para um fundo: baixa o anexo/regulamento vigente (se mudou), lê as taxas
    e grava. Devolve o status (ok, parcial, falhou, igual, não achado)."""
    cnpj = fund_id.split("-")[0]
    known = store.regdoc_names(cnpj)
    with store.released():
        r = read_regulation(client or cvm_docs.shared_client(), cnpj, known)
    save_regulation(store, r)
    return r.status


def run_regulation_robot(
    open_store: Callable[[], DataStore],
    say: Callable[[str], None],
    *,
    budget_s: float,
    batch: int,
    workers: int = REG_WORKERS,
    stop: Callable[[], bool] = lambda: False,
    client: cvm_docs.CvmDocsClient | None = None,
    only: Collection[str] | None = None,
) -> dict[str, int]:
    """Robô dos regulamentos com ``workers`` leitores em paralelo, que dividem um cliente só (o
    ritmo dos pedidos à CVM é comum e se ajusta às respostas). O banco só é aberto para escolher
    os fundos e para gravar (a cada poucos resultados), assim o app continua usando a base
    enquanto o robô trabalha."""
    import time
    from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait

    stats: dict[str, int] = {}
    if not cvm_docs.pdf_available():
        say("Regulamentos não lidos — sem leitor de PDF (instale poppler-utils ou pypdf)")
        return stats
    with open_store() as store:
        todo = store.regdoc_candidates(batch, prefer=_user_funds(store.path.parent), only=only)
        known = {c: store.regdoc_names(c) for c in todo}
        summary = store.system_summary()
    base = summary.get("reg_checked")
    already = base if isinstance(base, int) else 0  # lidos antes desta rodada (continua daí)
    active = summary.get("funds_active")
    if not todo:
        return stats
    client = client or cvm_docs.shared_client()
    busy0 = client.pacer.busy_count

    def job(cnpj: str) -> RegResult:
        return read_regulation(client, cnpj, known[cnpj])

    owner: dict[Future[RegResult], str] = {}
    start, queue = time.monotonic(), list(todo)
    pending: list[RegResult] = []
    running: set[Future[RegResult]] = set()
    saved = time.monotonic()

    def flush() -> None:
        nonlocal saved
        saved = time.monotonic()
        if pending:
            with open_store() as store:
                for r in pending:
                    save_regulation(store, r)
            pending.clear()

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while queue or running:
            while queue and len(running) < workers and not stop() \
                    and time.monotonic() - start < budget_s:  # fmt: skip
                cnpj = queue.pop(0)
                fut = pool.submit(job, cnpj)
                owner[fut] = cnpj
                running.add(fut)
            if not running:
                break
            finished, running = wait(running, return_when=FIRST_COMPLETED)
            for fut in finished:
                done += 1
                cnpj = owner.pop(fut)
                head = _reg_head(already + done, active, done, time.monotonic() - start)
                try:
                    r = fut.result()
                except Exception as exc:  # um fundo com problema não para o robô
                    stats["erro"] = stats.get("erro", 0) + 1
                    say(f"{head} · {_fmt_cnpj(cnpj)}: erro ({type(exc).__name__}: {exc})")
                    continue
                stats[r.status] = stats.get(r.status, 0) + 1
                pending.append(r)
                say(f"{head} · {_fmt_cnpj(cnpj)}: {_reg_outcome(r)}")
            if len(pending) >= SAVE_EVERY or time.monotonic() - saved > SAVE_EVERY_S:
                flush()
    flush()
    busy = client.pacer.busy_count - busy0
    if done:
        rate = done * 60 / max(1e-6, time.monotonic() - start)
        say(
            f"Regulamentos: {done} fundos nesta rodada, ≈ {rate:.0f} fundos/min; ritmo "
            f"{client.pacer.rate():.1f} pedidos/s"
            + (f", {busy} avisos de CVM ocupada (o ritmo foi reduzido)" if busy else "")
        )
    return stats


def _user_funds(data_dir: Path) -> set[str]:
    """Fundos das carteiras e universos do usuário (``carteiras.json`` ao lado da base)."""
    from polinvest.market.portfolios import FILE_NAME, PortfolioLibrary

    try:
        return PortfolioLibrary(data_dir / FILE_NAME).fund_ids()
    except Exception:  # o arquivo é do usuário: se não der para ler, segue a ordem normal
        return set()


def regulation_interest(store: DataStore) -> set[str]:
    """Fundos de interesse para o robô em modo padrão: os das carteiras e universos do usuário e
    os que já tiveram o regulamento baixado (para revê-los a cada 120 dias)."""
    read = {str(r[0]) for r in store._run("SELECT fund_id FROM fund_regdoc")}
    return {x.split("-")[0] for x in _user_funds(store.path.parent)} | read


def _reg_head(checked: int, active: object, done: int, elapsed: float) -> str:
    """Cabeçalho do progresso, com ritmo e previsão: "Regulamentos na CVM: 1.234 de ~18.045
    fundos consultados · ≈ 25 fundos/min, faltam ~11 h"."""
    head = f"Regulamentos na CVM: {checked:,}".replace(",", ".")
    if isinstance(active, int) and active > 0:
        head += f" de ~{active:,}".replace(",", ".")
    head += " fundos consultados"
    if done >= 5 and elapsed > 0:
        rate = done * 60 / elapsed
        head += f" · ≈ {rate:.0f} fundos/min"
        if isinstance(active, int) and active > checked and rate > 0:
            head += f", faltam ~{_fmt_eta((active - checked) / rate)}"
    return head


def _fmt_eta(minutes: float) -> str:
    if minutes < 60:
        return f"{max(1, round(minutes))} min"
    if minutes < 48 * 60:
        return f"{minutes / 60:.0f} h"
    return f"{minutes / 1440:.0f} dias"


def update_regulation_pack(store: DataStore, dl: Downloader, say: Callable[[str], None]) -> int:
    """Baixa o arquivo de regulamentos publicado (alguns MB) e junta o que for novo."""
    from polinvest.data import seed

    say("Fundos: taxas dos regulamentos (arquivo publicado)…")
    try:
        with store.released():
            raw = dl.get("github", seed.REG_URL, name=seed.REG_FILE)
    except Exception as exc:  # sem rede ou ainda não publicado: fica o que já está na base
        say(f"Fundos: arquivo de regulamentos indisponível ({exc}); mantidas as taxas da base")
        return 0
    n = seed.merge_regulations(store, raw.path)
    say(f"Fundos: regulamentos: {n} fundos novos ou atualizados")
    return n


def update_fund_regulations(
    store: DataStore, say: Callable[[str], None], *, budget_s: float, batch: int = REG_BATCH
) -> int:
    """Robô dos regulamentos dentro da atualização de fundos (a base é solta enquanto roda)."""
    with store.released():
        stats = run_regulation_robot(
            lambda: DataStore(store.path), lambda m: say("Fundos: " + m[0].lower() + m[1:]),
            budget_s=budget_s, batch=batch,
        )  # fmt: skip
    n = sum(stats.values())
    if n:
        say(f"Fundos: {n} regulamentos consultados ({stats.get('ok', 0)} com taxa lida)")
    return n


def update_fund_portfolios(
    store: DataStore, dl: Downloader, today: date, say: Callable[[str], None]
) -> int:
    """Baixa os meses recentes da CDA e recalcula as carteiras se algo mudou. Os 2 meses mais
    novos são revistos toda semana; os demais, uma vez por mês enquanto ainda podem ter posições
    em sigilo (a CVM republica o mês aberto quando o prazo vence). Cada mês lido fica guardado
    na base, e só o mês novo ou republicado é lido de novo."""
    from polinvest.market import fund_portfolio

    months: list[str] = []
    changed = False
    have = store.cda_months()
    yy, mm = today.year, today.month
    for _ in range(CDA_LOOKBACK):
        yy, mm = (yy - 1, 12) if mm == 1 else (yy, mm - 1)
        if len(months) == CDA_MONTHS:
            break
        key = f"{yy}{mm:02d}"
        name, fname = f"CVM_CDA_{key}", f"cda_fi_{key}.zip"
        month_end = date(yy + mm // 12, mm % 12 + 1, 1) - timedelta(days=1)
        fresh = (len(months) < 2 and not store.b3_file_recent(name, today - timedelta(days=REGISTRY_REFRESH_DAYS))) or (
            (today - month_end).days <= CDA_SECRECY_DAYS
            and not store.b3_file_recent(name, today - timedelta(days=CDA_RECHECK_DAYS))
        )  # fmt: skip
        cached = _archived(dl, "cvm", fname)
        if store.b3_file_done(name) and not fresh and key in have:
            months.append(key)  # já importado: não precisa da cópia local (pode ter sido limpa)
            continue
        if store.b3_file_done(name) and cached is not None and not fresh:
            if key not in have:  # baixado antes desta versão: lê a cópia local uma vez
                say(f"Fundos: lendo carteira {mm:02d}/{yy} (cópia local)…")
                with store.released():
                    pos = cvm.parse_cda(cached.read_bytes())
                store.replace_cda_month(key, pos)
                changed = True
            months.append(key)
            continue
        say(f"Fundos: carteiras {mm:02d}/{yy} (composição da CVM)…")
        try:
            with store.released():
                raw = dl.get("cvm", cvm.cda_url(yy, mm), name=fname, check=cvm.expect_zip)
        except NotFound:
            continue  # mês ainda não publicado
        store.record_raw(raw)
        store.mark_b3_file(name, len(raw.content))
        same = cached is not None and cached.name.endswith(raw.sha256[:12])
        if same and key in have:  # republicação ainda não saiu: nada a reler
            months.append(key)
            continue
        with store.released():
            pos = cvm.parse_cda(raw.content)
        store.replace_cda_month(key, pos)
        months.append(key)
        changed = True
    empty = not store._run("SELECT count(*) FROM fund_portfolio")[0][0]
    if not months or not (changed or empty):
        return 0
    say("Fundos: abrindo carteiras (resumo do mês mais recente, detalhe da última aberta)…")
    data = store.cda_positions(months)
    with store.released():
        summary, top = fund_portfolio.summarize(
            fund_portfolio.latest_positions(data), fund_portfolio.open_positions(data)
        )
    store.replace_fund_portfolio(summary, top)
    return len(summary)


EVENTS_REFRESH_DAYS = 7  # a B3 mostra ~12 meses de proventos: semanal não perde nada


def update_events(
    store: DataStore,
    today: date,
    *,
    raw_dir: Path,
    progress: Progress | None = None,
    force: bool = False,
) -> UpdateResult:
    """Consulta a página de cada empresa/FII (em paralelo, com limite) e acumula os eventos."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    say = progress or (lambda _m: None)
    companies = [
        c for c in store.b3_companies(today - timedelta(days=400))
        if force or not store.b3_file_recent(f"EV_{c}", today - timedelta(days=EVENTS_REFRESH_DAYS))
    ]  # fmt: skip
    new, failed = 0, []
    with Downloader(raw_dir, retries=1, min_interval=0.2, timeout=45.0) as dl:

        def fetch(c: str) -> tuple[str, pd.DataFrame]:
            raw = dl.get(
                "b3_eventos",
                b3_events.url(c),
                name=f"eventos_{c}.json",
                check=b3_events.expect_json,
            )
            return c, b3_events.parse(raw.content)

        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = {pool.submit(fetch, c): c for c in companies}
            for n, fut in enumerate(as_completed(futures), 1):
                c = futures[fut]
                try:
                    _c, frame = fut.result()
                except Exception:
                    failed.append(c)
                    continue
                new += store.add_b3_events(frame)
                store.mark_b3_file(f"EV_{c}", len(frame))
                if n % 50 == 0:
                    say(f"Proventos: {n}/{len(companies)} empresas consultadas")
    # empresas sem página (canceladas) ou servidor lento: não invalidam o conjunto
    fail = "B3 não respondeu" if companies and len(failed) == len(companies) > 20 else ""
    if failed:
        say(f"Proventos: {len(failed)} empresas sem resposta; ficam para a próxima atualização")
    from polinvest.data.b3_quality import infer_splits

    inferred = infer_splits(store)
    store.replace_inferred_events(inferred)
    say(
        f"Proventos: {len(inferred)} desdobramentos/grupamentos deduzidos do COTAHIST (não listados pela B3)"
    )
    return UpdateResult("PROVENTOS", new, store.b3_events_count(), None, 0, 0, fail)


DAILY_LOOKBACK_DAYS = 31  # lacuna maior que isso no ano corrente → baixa o arquivo anual


def backfill_dist(store: DataStore, raw_dir: Path, say: Progress) -> None:
    """Migração: relê os COTAHIST já arquivados para preencher o nº de distribuição."""
    files = sorted((raw_dir / "b3_cotahist").glob("*/COTAHIST_*.zip_*"))
    for n, path in enumerate(files, 1):
        say(f"COTAHIST: relendo arquivo guardado {n}/{len(files)} ({path.name.split('.')[0]})…")
        try:
            frame = cotahist.parse(path.read_bytes())
        except Exception:
            continue
        store.backfill_b3_dist(frame)


def update_cotahist(
    store: DataStore,
    dl: Downloader,
    today: date,
    *,
    first_year: int,
    progress: Progress | None = None,
) -> UpdateResult:
    """Anuais completos uma vez; no ano corrente, arquivos diários só dos dias que faltam."""
    say = progress or (lambda _m: None)
    new = 0
    if store.b3_missing_dist():
        backfill_dist(store, dl.raw_dir, say)
    _lo, last = store.b3_range()
    year_start = date(today.year, 1, 1)
    if (
        last is None
        or last < year_start - timedelta(days=1)
        or (today - last).days > DAILY_LOOKBACK_DAYS
    ):
        # ano corrente sem dados (ou lacuna grande): o anual do ano traz tudo até ontem
        name = f"A{today.year}"
        say(f"COTAHIST {today.year}: baixando arquivo do ano até hoje…")
        try:
            with store.released():
                raw = dl.get(
                    "b3_cotahist",
                    cotahist.annual_url(today.year),
                    name=f"COTAHIST_{name}.zip",
                    check=cotahist.expect_zip,
                )
                frame = cotahist.parse(raw.content)
            store.record_raw(raw)
            new += store.ingest_b3(f"{name}_parcial_{today:%Y%m%d}", frame)
        except NotFound:
            pass  # início de janeiro: o arquivo do ano ainda não existe
        _lo, last = store.b3_range()

    d = (last or year_start) + timedelta(days=1)
    while d <= today:
        if d.weekday() < 5:
            name = f"D{d:%d%m%Y}"
            if not store.b3_file_done(name):
                try:
                    raw = dl.get(
                        "b3_cotahist",
                        cotahist.daily_url(d),
                        name=f"COTAHIST_{name}.zip",
                        check=cotahist.expect_zip,
                    )
                except NotFound:
                    d += timedelta(days=1)
                    continue  # feriado ou pregão ainda não publicado
                store.record_raw(raw)
                new += store.ingest_b3(name, cotahist.parse(raw.content))
                say(f"COTAHIST {d:%d/%m/%Y}: ok")
        d += timedelta(days=1)
    _lo, last = store.b3_range()
    # anos anteriores, do mais novo para o mais antigo: os ETFs recentes chegam primeiro
    for year in range(today.year - 1, first_year - 1, -1):
        name = f"A{year}"
        if store.b3_file_done(name):
            continue
        say(f"COTAHIST {year}: baixando arquivo anual…")
        with store.released():  # download e leitura sem segurar a base
            raw = dl.get(
                "b3_cotahist",
                cotahist.annual_url(year),
                name=f"COTAHIST_{name}.zip",
                check=cotahist.expect_zip,
            )
            frame = cotahist.parse(raw.content)
        store.record_raw(raw)
        new += store.ingest_b3(name, frame)
        say(f"COTAHIST {year}: ok ({store.b3_count():,} linhas no total)".replace(",", "."))
    return UpdateResult("COTAHIST", new, store.b3_count(), last, 0, 0)


def update_ohlc(
    store: DataStore, dl: Downloader, *, enable_yahoo: bool, progress: Progress | None = None
) -> UpdateResult:
    """Baixa (incremental) o OHLC diário de todos os indicadores com fonte remota."""
    from polinvest.market.history import HISTORY, _load_remote

    say = progress or (lambda _m: None)
    new, failures = 0, []
    before = store.ohlc_total()
    for key, spec in HISTORY.items():
        if spec.provider == "bitstamp" or (
            spec.provider == "yahoo" and enable_yahoo and not spec.symbol.endswith(".SA")
        ):
            say(f"OHLC {key} ({spec.provider})…")
            try:
                _load_remote(key, spec, store, True, dl)
            except Exception as exc:
                failures.append(f"{key}: {exc}"[:80])
    new = store.ohlc_total() - before
    fail = "; ".join(failures[:3]) + (f" (+{len(failures) - 3})" if len(failures) > 3 else "")
    return UpdateResult("OHLC", new, store.ohlc_total(), None, 0, 0, fail)


def update_tesouro(store: DataStore, dl: Downloader, today: date) -> UpdateResult:
    raw, frame = tesouro.download(dl, today)
    store.record_raw(raw)
    new = store.replace_tesouro(frame)
    last = max(frame["date"]) if not frame.empty else None
    return UpdateResult("TESOURO", new, store.tesouro_count(), last, 0, 0)


def update_series(
    store: DataStore, dl: Downloader, spec: SeriesSpec, today: date, *, full: bool = False
) -> UpdateResult:
    store.register_series(spec)
    new = 0
    if spec.source == "derivado":
        # recalculada inteira a partir das séries de origem (pequena e determinística)
        _deps, compute = DERIVED[spec.series_id]
        frame = compute(store)
        before = store.count(spec.series_id)
        store.delete_observations(spec.series_id)  # método pode mudar: recalcula do zero
        store.upsert_observations(spec.series_id, frame, None)
        new = store.count(spec.series_id) - before
    else:
        since = None if full else store.last_date(spec.series_id)
        for raw, frame in FETCHERS[spec.source](dl, spec, since, today):
            file_id = store.record_raw(raw)
            new += store.upsert_observations(spec.series_id, frame, file_id)
    store.touch(spec.series_id)

    issues = validate(spec, store.get_series(spec.series_id), today)
    store.replace_issues(spec.series_id, issues)
    return UpdateResult(
        spec.series_id,
        new,
        store.count(spec.series_id),
        store.last_date(spec.series_id),
        errors=sum(1 for i in issues if i[2] == "error"),
        warnings=sum(1 for i in issues if i[2] == "warning"),
    )


def _lane(sid: str) -> str:
    """Fila de cada série/conjunto: uma por servidor (cada uma respeita o limite de pedidos do
    seu servidor; filas diferentes rodam em paralelo). PROVENTOS depende do COTAHIST."""
    if sid in SERIES:
        return SERIES[sid].source
    return {"COTAHIST": "b3_arquivos", "PROVENTOS": "b3_arquivos", "FUNDOS": "cvm"}.get(
        sid, sid.lower()
    )


def update_all(
    store: DataStore,
    series_ids: Iterable[str] | None = None,
    *,
    progress: Progress | None = None,
    full: bool = False,
    downloader: Downloader | None = None,
    enable_yahoo: bool = False,
    cotahist_from: int = cotahist.DEFAULT_FIRST_YEAR,
    funds_from: int = cvm.DEFAULT_FIRST_YEAR,
) -> list[UpdateResult]:
    """Atualiza as séries pedidas (padrão: todas). Uma falha não interrompe as demais.

    Servidores diferentes (Banco Central, B3, ANBIMA, Tesouro, CVM…) em paralelo, cada um na
    sua fila e com a sua conexão à base; as derivadas no fim, a partir das de origem."""
    today = date.today()
    ids = list(series_ids) if series_ids else [*SERIES, *DATASETS]
    unknown = [i for i in ids if i not in SERIES and i not in DATASETS]
    if unknown:
        raise KeyError(f"séries desconhecidas: {', '.join(unknown)}")
    derived = [i for i in ids if i in SERIES and SERIES[i].source == "derivado"]
    lanes: dict[str, list[str]] = {}
    for sid in ids:
        if sid not in derived:
            lanes.setdefault(_lane(sid), []).append(sid)
    order = {sid: n for n, sid in enumerate([*[i for i in ids if i not in derived], *derived], 1)}
    total = len(ids)
    dl = downloader or Downloader(store.raw_dir)

    def one(st: DataStore, sid: str) -> UpdateResult:
        n = order[sid]
        name = SERIES[sid].name if sid in SERIES else DATASETS[sid]
        source = SERIES[sid].source if sid in SERIES else sid.lower()
        if progress:
            progress(f"[{n}/{total}] {name} ({source})…")
        try:
            if sid == "TESOURO":
                res = update_tesouro(st, dl, today)
            elif sid == "COTAHIST":
                res = update_cotahist(st, dl, today, first_year=cotahist_from, progress=progress)
            elif sid == "FUNDOS":
                res = update_funds(st, dl, today, first_year=funds_from, progress=progress)
            elif sid == "PROVENTOS":
                res = update_events(st, today, raw_dir=dl.raw_dir, progress=progress)
            elif sid == "OHLC":
                res = update_ohlc(st, dl, enable_yahoo=enable_yahoo, progress=progress)
            else:
                res = update_series(st, dl, SERIES[sid], today, full=full)
        except Exception as exc:  # falha isolada por série
            if sid in SERIES:
                res = UpdateResult(sid, 0, st.count(sid), st.last_date(sid), 0, 0, str(exc))
            else:
                res = UpdateResult(sid, 0, 0, None, 0, 0, str(exc))
        st.record_check(sid, not res.failure)
        if progress:
            msg = res.failure or f"+{res.new_rows} novas, {res.total_rows} no total"
            progress(f"[{n}/{total}] {name}: {msg}")
        return res

    def run_lane(sids: list[str], own: bool) -> list[UpdateResult]:
        if not own:
            return [one(store, sid) for sid in sids]
        with DataStore(store.path) as st:  # conexão própria da thread
            return [one(st, sid) for sid in sids]

    results: list[UpdateResult] = []
    try:
        groups = list(lanes.values())
        if len(groups) <= 1:
            for g in groups:
                results += run_lane(g, own=False)
        else:
            with ThreadPoolExecutor(max_workers=len(groups)) as pool:
                for out in pool.map(lambda g: run_lane(g, own=True), groups):
                    results += out
        for sid in derived:
            results.append(one(store, sid))
    finally:
        if downloader is None:
            dl.close()
    results.sort(key=lambda r: order.get(r.series_id, 0))
    # arquivos baixados sem uso há 7 dias: apaga (todos podem ser baixados de novo)
    with contextlib.suppress(OSError):
        pruned = prune_raw(store.raw_dir)
        if pruned.files and progress:
            progress(f"Limpeza: {pruned.files} arquivos baixados antigos apagados "
                     f"({pruned.bytes / 1e6:.0f} MB)")  # fmt: skip
    return results


# ---------------------------------------------------------------------------------------------
# robô de regulamentos em laço (app ou comando ``polinvest data regulamentos``)

REG_ROUND = 300  # fundos por lote (as taxas totais e notas são recalculadas ao fim de cada lote)
REG_LOCK = "regulamentos.lock"


class RegLock:
    """Trava de arquivo (na pasta da base) para só um robô de regulamentos rodar por vez —
    dois dividiriam o limite de pedidos da CVM e os dois ficariam lentos. Some sozinha se o
    processo terminar (Linux e Windows)."""

    def __init__(self, data_dir: Path) -> None:
        self.path = data_dir / REG_LOCK
        self._fh: Any = None

    def acquire(self) -> bool:
        from polinvest.filelock import try_lock

        if self._fh is not None:
            return True
        self._fh = try_lock(self.path)
        return self._fh is not None

    def release(self) -> None:
        from polinvest.filelock import unlock

        unlock(self._fh)
        self._fh = None

    def held_elsewhere(self) -> bool:
        """Outro processo está com a trava (sem tomá-la)."""
        if self._fh is not None:
            return False
        if self.acquire():
            self.release()
            return False
        return True


def run_regulation_loop(
    db_path: Path | None,
    say: Callable[[str], None],
    *,
    stop: Callable[[], bool] = lambda: False,
    on_round: Callable[[], None] = lambda: None,
    only: Collection[str] | None = None,
) -> dict[str, int]:
    """Lotes do robô até não haver mais o que ler (ou ``stop``); depois de cada lote recalcula a
    taxa total e as notas dos fundos. ``only``: só estes fundos (os de interesse do usuário)."""
    total: dict[str, int] = {}
    while not stop():
        stats = run_regulation_robot(
            lambda: DataStore(db_path), say, budget_s=3600, batch=REG_ROUND, stop=stop, only=only
        )
        for k, v in stats.items():
            total[k] = total.get(k, 0) + v
        if not stats:
            break  # nada mais a ler
        say("Regulamentos: recalculando taxa total e notas…")
        with DataStore(db_path) as store:
            store.compute_fee_total()
            store.rate_funds()
        on_round()
    return total
