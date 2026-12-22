"""Linha de comando: `polinvest <comando>`."""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from polinvest import __version__, fmt
from polinvest.quotes import DEFAULT_PANEL, INDICATORS, fetch_quotes
from polinvest.settings import Settings, config_dir, data_dir


def _cmd_quotes(args: argparse.Namespace) -> int:
    settings = Settings.load()
    enable_yahoo = args.yahoo or settings.enable_yahoo
    keys = args.keys or settings.panel_keys or DEFAULT_PANEL
    print(f"{'Indicador':<30} {'Valor':>14} {'Dia':>11}  {'Horário':<17} Fonte")
    print("-" * 92)
    for q in fetch_quotes(keys, enable_yahoo=enable_yahoo):
        ind = INDICATORS[q.key]
        if not q.ok:
            print(f"{q.label:<30} {'—':>14} {'':>11}  {'':<17} {q.note}")
            continue
        assert q.value is not None
        value = fmt.num(q.value, ind.decimals) + (ind.unit and f" {ind.unit}")
        change = fmt.change(q.change_pct, q.change_abs, is_rate=ind.unit == "%")
        when = fmt.when(q.timestamp, date_only=ind.provider == "bcb")
        print(f"{q.label:<30} {value:>14} {change:>11}  {when:<17} {q.source}")
    if not enable_yahoo:
        print(
            "\nEUA, commodities e ETFs americanos dependem do provedor opcional Yahoo: use --yahoo."
        )
    return 0


def _cmd_data_update(args: argparse.Namespace) -> int:
    from polinvest.data.store import DataStore
    from polinvest.data.update import update_all

    with DataStore() as store:
        print(f"Base: {store.path}")
        results = update_all(
            store,
            args.series or None,
            progress=print,
            full=args.full,
            enable_yahoo=args.yahoo or Settings.load().enable_yahoo,
            cotahist_from=args.cotahist_desde,
            funds_from=args.fundos_desde,
        )
    failed = [r for r in results if r.failure]
    print(f"\n{len(results) - len(failed)} séries atualizadas, {len(failed)} com falha.")
    return 1 if failed else 0


def _cmd_data_regulations(args: argparse.Namespace) -> int:
    """Robô de regulamentos da CVM fora do app: roda até ler tudo; com --continuo, volta a
    verificar a cada --intervalo horas (Ctrl+C para)."""
    import time

    from polinvest.data.store import default_db_path
    from polinvest.data.update import RegLock, run_regulation_loop

    db = default_db_path()
    lock = RegLock(db.parent)
    if not lock.acquire():
        print("O robô de regulamentos já está rodando (no app ou em outro terminal).")
        return 1

    def say(text: str) -> None:
        print(f"{time.strftime('%H:%M:%S')}  {text}", flush=True)

    say(f"Base: {db} — Ctrl+C para parar (o que já foi lido fica gravado)")
    if not args.todos:
        say("Só os fundos de interesse: os das carteiras e universos e os já baixados "
            "(use --todos para todos os fundos; leva horas).")  # fmt: skip
    try:
        while True:
            only = None
            if not args.todos:
                from polinvest.data.store import DataStore
                from polinvest.data.update import regulation_interest

                with DataStore(db) as store:
                    only = regulation_interest(store)
            stats = run_regulation_loop(None, say, only=only)
            n, ok = sum(stats.values()), stats.get("ok", 0)
            say(f"Rodada completa: {n} fundos consultados, {ok} com taxa lida."
                if n else "Nada novo para ler (todos lidos há menos de 120 dias).")  # fmt: skip
            if not args.continuo:
                return 0
            say(f"Próxima verificação em {args.intervalo:g} h.")
            time.sleep(args.intervalo * 3600)
    except KeyboardInterrupt:
        say("Parado pelo usuário.")
        return 130
    finally:
        lock.release()


def _cmd_data_clean(args: argparse.Namespace) -> int:
    """Limpeza da base: arquivos baixados sem uso, retenção da cota diária dos fundos,
    reorganização e cópia para um arquivo novo. Precisa do app fechado."""
    import time

    from polinvest.data import maintenance as mt
    from polinvest.data.store import DataStore, default_db_path
    from polinvest.data.update import RegLock, _user_funds

    db = default_db_path()
    data_dir = db.parent

    def say(text: str) -> None:
        print(f"{time.strftime('%H:%M:%S')}  {text}", flush=True)

    def mb(n: float) -> str:
        return f"{n / 1e6:,.0f} MB".replace(",", ".")

    app_lock, reg_lock = mt.AppLock(data_dir), RegLock(data_dir)
    if not app_lock.acquire(exclusive=True):
        print("Feche o app Polinvest antes de limpar a base.")
        return 1
    if not reg_lock.acquire():
        app_lock.release()
        print("O robô de regulamentos está rodando: pare-o (Ctrl+C no terminal) e tente de novo.")
        return 1
    try:
        raw = db.parent / "raw"
        pr = mt.prune_raw(raw, keep_days=0 if args.arquivos_agora else mt.RAW_KEEP_DAYS)
        say(f"Arquivos baixados: {pr.files} apagados ({mb(pr.bytes)}), {pr.kept} em uso mantidos.")
        with DataStore(db) as store:
            hot = mt.hot_funds(store, _user_funds(data_dir))
            say(
                f"Cota diária dos fundos: aplicando a retenção ({len(hot)} fundos em uso guardam tudo)…"
            )
            c = mt.compact_fund_daily(store, hot)
            say(f"  {c.rows_before:,} → {c.rows_after:,} linhas".replace(",", "."))
            say("Reorganizando cotações da B3 e carteiras da CVM (sem perder linhas)…")
            mt.resort_tables(store)
        size0, size1 = mt.rewrite_file(db, say)
        say(f"Base: {mb(size0)} → {mb(size1)}. Regulamentos, notas, cadastro e lâminas intactos.")
    finally:
        reg_lock.release()
        app_lock.release()
    return 0


def _say(text: str) -> None:
    import time

    print(f"{time.strftime('%H:%M:%S')}  {text}", flush=True)


def _cmd_data_seed_build(args: argparse.Namespace) -> int:
    """Monta a base pronta (GitHub Actions, toda semana): atualiza tudo, aplica a retenção e
    escreve o arquivo comprimido + manifest.json em --saida."""
    from polinvest.data import maintenance as mt
    from polinvest.data import seed
    from polinvest.data.store import DataStore
    from polinvest.data.update import update_all

    with DataStore() as store:
        if not args.sem_atualizar:
            results = update_all(store, progress=_say, enable_yahoo=True)
            failed = [r.series_id for r in results if r.failure]
            if failed:
                _say(f"Falharam: {', '.join(failed)} (a base pronta sai sem a parte nova deles)")
        _say("Aplicando a retenção da cota diária dos fundos e reorganizando…")
        mt.compact_fund_daily(store, set())
        mt.resort_tables(store)
        seed.build(store, Path(args.saida), _say)
    return 0


def _cmd_data_seed_install(args: argparse.Namespace) -> int:
    """Carrega a base pronta numa base local (as tabelas que já têm dados ficam como estão)."""
    from polinvest.data import seed
    from polinvest.data.store import DataStore

    with DataStore() as store:
        seed.install(store, _say, url=args.url or seed.MANIFEST_URL)
    return 0


def _cmd_data_regulation_pack(args: argparse.Namespace) -> int:
    """Grava os regulamentos lidos num arquivo pequeno, para publicar junto da base pronta."""
    from polinvest.data import seed
    from polinvest.data.store import DataStore

    with DataStore() as store:
        path, rows = seed.build_regulations(store, Path(args.saida))
    _say(f"{rows} fundos em {path} ({path.stat().st_size / 1e6:.1f} MB)")
    _say(f"Publicar: anexar à release '{seed.RELEASE_TAG}' (substituindo o anterior), ex.:")
    _say(f"  gh release upload {seed.RELEASE_TAG} {path} --clobber -R {seed.REPO}")
    return 0


def _cmd_data_check_b3(args: argparse.Namespace) -> int:
    from polinvest.data.b3_quality import JUMP, suspicious_jumps
    from polinvest.data.store import DataStore

    with DataStore() as store:
        jumps = suspicious_jumps(store, since=date(args.desde, 1, 1))
    n_tickers = jumps["ticker"].nunique()
    print(
        f"Saltos diários acima de {JUMP:.0%} após ajuste por eventos: {len(jumps)} em {n_tickers} ativos"
    )
    for t, grp in jumps.groupby("ticker"):
        days = ", ".join(f"{r.date:%d/%m/%Y} ({r.change:+.0%})" for r in grp.head(4).itertuples())
        more = f" (+{len(grp) - 4})" if len(grp) > 4 else ""
        print(f"  {t:<8} {days}{more}")
    return 0


def _cmd_data_status(_: argparse.Namespace) -> int:
    from polinvest.data.store import DataStore

    with DataStore() as store:
        rows = store.status() + store.dataset_status()
        print(f"Base: {store.path}\n")
    if not rows:
        print("Base vazia. Rode: polinvest data update")
        return 0
    print(
        f"{'Série':<12} {'Nome':<40} {'Fonte':<9} {'Início':<11} {'Fim':<11} {'Obs.':>10}  Qualidade"
    )
    print("-" * 112)
    for r in rows:
        first = f"{r.first_date:%d/%m/%Y}" if r.first_date else "—"
        last = f"{r.last_date:%d/%m/%Y}" if r.last_date else "—"
        quality = "ok" if not (r.errors or r.warnings) else f"{r.errors} erros, {r.warnings} avisos"
        print(
            f"{r.series_id:<12} {r.name[:40]:<40} {r.source:<9} {first:<11} {last:<11} {r.n_obs:>10,}  {quality}".replace(
                ",", "."
            )
        )
    return 0


def _cmd_data_show(args: argparse.Namespace) -> int:
    from polinvest.data.store import DataStore

    with DataStore() as store:
        s = store.get_series(args.series)
        issues = store.issues(args.series)
    if s.empty:
        print(f"Série {args.series} vazia ou inexistente.")
        return 1
    for d, v in s.tail(args.tail).items():
        print(f"{d:%d/%m/%Y}  {fmt.num(v, 6)}")
    if args.issues and not issues.empty:
        print("\nProblemas de qualidade:")
        for r in issues.itertuples():
            when = f"{r.date:%d/%m/%Y}" if r.date is not None else ""
            print(f"  [{r.severity}] {when} {r.rule}: {r.detail}")
    return 0


def _cmd_data_return(args: argparse.Namespace) -> int:
    from polinvest.data.catalog import SERIES
    from polinvest.data.store import DataStore
    from polinvest.data.transforms import period_return

    spec = SERIES[args.series]
    with DataStore() as store:
        s = store.get_series(args.series)
    ret = period_return(spec.kind, s, args.start, args.end)
    print(f"{spec.name}: {fmt.num(ret, 2)}% de {args.start:%d/%m/%Y} a {args.end:%d/%m/%Y}")
    return 0


def _iso(value: str) -> date:
    return date.fromisoformat(value)


def _cmd_paths(_: argparse.Namespace) -> int:
    print(f"dados:         {data_dir()}")
    print(f"configuração:  {config_dir()}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="polinvest", description="Polinvest: carteiras sem conflito de interesses."
    )
    p.add_argument("--version", action="version", version=f"polinvest {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    q = sub.add_parser("quotes", help="mostra os indicadores do dia (painel 'Mercado hoje')")
    q.add_argument(
        "keys", nargs="*", help=f"indicadores (padrão: todos). Opções: {', '.join(INDICATORS)}"
    )
    q.add_argument(
        "--yahoo", action="store_true", help="ativa o provedor opcional Yahoo nesta execução"
    )
    q.set_defaults(func=_cmd_quotes)

    from polinvest.data.catalog import SERIES

    data = sub.add_parser("data", help="base de dados histórica local")
    dsub = data.add_subparsers(dest="data_cmd", required=True)
    up = dsub.add_parser("update", help="baixa/atualiza as séries (incremental)")
    up.add_argument(
        "series",
        nargs="*",
        help=f"séries ou conjuntos (padrão: todos): {', '.join([*SERIES, 'TESOURO', 'COTAHIST', 'OHLC', 'PROVENTOS', 'FUNDOS'])}",
    )
    up.add_argument("--full", action="store_true", help="rebaixa todo o histórico")
    up.add_argument("--yahoo", action="store_true", help="inclui o OHLC do provedor opcional Yahoo")
    up.add_argument(
        "--fundos-desde",
        type=int,
        default=2015,
        metavar="ANO",
        help="primeiro ano das cotas diárias de fundos da CVM (padrão 2015; mínimo 2000; ~80 MB por ano)",
    )
    up.add_argument(
        "--cotahist-desde",
        type=int,
        default=1994,
        metavar="ANO",
        help="primeiro ano do COTAHIST da B3 (padrão 1994; mínimo 1986; anos recentes têm ~100 MB)",
    )
    up.set_defaults(func=_cmd_data_update)
    rg = dsub.add_parser(
        "regulamentos",
        help="robô que lê na CVM os regulamentos dos fundos (taxas), fora do app",
    )
    rg.add_argument("--todos", action="store_true",
                    help="todos os fundos ativos (padrão: só os das carteiras/universos e os já "
                    "baixados; os demais se pedem na aba Fundos)")  # fmt: skip
    rg.add_argument("--continuo", action="store_true",
                    help="não termina: depois de ler tudo, verifica de novo a cada --intervalo")  # fmt: skip
    rg.add_argument("--intervalo", type=float, default=6.0, metavar="HORAS",
                    help="horas entre verificações no modo --continuo (padrão 6)")  # fmt: skip
    rg.set_defaults(func=_cmd_data_regulations)
    cl = dsub.add_parser(
        "limpar",
        help="diminui a base: apaga arquivos baixados sem uso há 7 dias, guarda só uma cota por "
        "mês dos fundos fora de uso (antes de ~5 anos) e reorganiza o arquivo (app fechado)",
    )
    cl.add_argument("--arquivos-agora", action="store_true",
                    help="apaga já todos os arquivos baixados (todos podem ser baixados de novo)")  # fmt: skip
    cl.set_defaults(func=_cmd_data_clean)
    rp = dsub.add_parser(
        "regulamentos-pacote",
        help="grava as taxas lidas dos regulamentos num arquivo pequeno, para publicar no GitHub",
    )
    rp.add_argument("--saida", required=True, metavar="PASTA", help="pasta de saída")
    rp.set_defaults(func=_cmd_data_regulation_pack)
    sb = dsub.add_parser(
        "base-construir",
        help="monta a base pronta (arquivo comprimido + manifest.json) para publicar no GitHub",
    )
    sb.add_argument("--saida", required=True, metavar="PASTA", help="pasta de saída")
    sb.add_argument("--sem-atualizar", action="store_true",
                    help="usa a base como está, sem baixar o que mudou")  # fmt: skip
    sb.set_defaults(func=_cmd_data_seed_build)
    si = dsub.add_parser("base-instalar", help="baixa a base pronta e a carrega na base local")
    si.add_argument("--url", default=None, metavar="URL",
                    help="manifest.json a usar (padrão: o do último build no GitHub)")  # fmt: skip
    si.set_defaults(func=_cmd_data_seed_install)
    ck = dsub.add_parser(
        "check-b3", help="saltos suspeitos nos preços da B3 após ajuste de eventos"
    )
    ck.add_argument(
        "--desde",
        type=int,
        default=2010,
        metavar="ANO",
        help="primeiro ano verificado (padrão 2010)",
    )
    ck.set_defaults(func=_cmd_data_check_b3)
    st = dsub.add_parser("status", help="cobertura e qualidade de cada série")
    st.set_defaults(func=_cmd_data_status)
    sh = dsub.add_parser("show", help="últimas observações de uma série")
    sh.add_argument("series", choices=list(SERIES))
    sh.add_argument("--tail", type=int, default=10)
    sh.add_argument("--issues", action="store_true", help="lista os problemas de qualidade")
    sh.set_defaults(func=_cmd_data_show)
    rt = dsub.add_parser("retorno", help="retorno acumulado de uma série num período")
    rt.add_argument("series", choices=list(SERIES))
    rt.add_argument("start", type=_iso, help="AAAA-MM-DD")
    rt.add_argument("end", type=_iso, help="AAAA-MM-DD")
    rt.set_defaults(func=_cmd_data_return)

    paths = sub.add_parser("paths", help="mostra onde o app guarda dados e configuração")
    paths.set_defaults(func=_cmd_paths)
    return p


def main(argv: list[str] | None = None) -> int:
    from polinvest.data.store import DataStoreBusy

    for stream in (sys.stdout, sys.stderr):
        # console do Windows (cp1252) não tem "≈", "→", "✓"…: UTF-8, trocando o que faltar
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    try:
        result: int = args.func(args)
    except DataStoreBusy as exc:
        print(f"Erro: {exc}.", file=sys.stderr)
        return 2
    return result


if __name__ == "__main__":
    sys.exit(main())
