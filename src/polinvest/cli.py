"""Linha de comando: `polinvest <comando>`."""

from __future__ import annotations

import argparse
import sys

from polinvest import __version__, fmt
from polinvest.quotes import DEFAULT_PANEL, INDICATORS, fetch_quotes
from polinvest.settings import Settings, config_dir, data_dir


def _cmd_quotes(args: argparse.Namespace) -> int:
    settings = Settings.load()
    enable_yahoo = args.yahoo or settings.enable_yahoo
    keys = args.keys or settings.panel_keys or DEFAULT_PANEL
    print(f"{'Indicador':<24} {'Valor':>14} {'Dia':>11}  {'Horário':<17} Fonte")
    print("-" * 86)
    for q in fetch_quotes(keys, enable_yahoo=enable_yahoo):
        ind = INDICATORS[q.key]
        if not q.ok:
            print(f"{q.label:<24} {'—':>14} {'':>11}  {'':<17} {q.note}")
            continue
        assert q.value is not None
        value = fmt.num(q.value, ind.decimals) + (ind.unit and f" {ind.unit}")
        change = fmt.change(q.change_pct, q.change_abs, is_rate=ind.unit == "%")
        when = fmt.when(q.timestamp, date_only=ind.provider == "bcb")
        print(f"{q.label:<24} {value:>14} {change:>11}  {when:<17} {q.source}")
    if not enable_yahoo:
        print("\nIBOV, S&P 500 e outros dependem do provedor opcional Yahoo: use --yahoo.")
    return 0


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

    paths = sub.add_parser("paths", help="mostra onde o app guarda dados e configuração")
    paths.set_defaults(func=_cmd_paths)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    result: int = args.func(args)
    return result


if __name__ == "__main__":
    sys.exit(main())
