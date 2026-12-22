"""Base pronta: em vez de cada instalação baixar e processar tudo das fontes (uma hora ou mais),
a primeira execução baixa um arquivo só, montado toda semana pelo GitHub Actions, e depois
atualiza só o que mudou desde então (o critério de sempre, em ``freshness``).

Montagem (``polinvest data base-construir``): atualiza tudo, copia as tabelas de dados para um
arquivo novo (sem as tabelas locais do usuário), comprime e escreve o manifesto com o SHA-256.

Instalação (``install``): só numa base vazia. Baixa o manifesto e o arquivo, confere o SHA-256 e
copia as tabelas para a base local com ``ATTACH`` — sem trocar o arquivo da base, que o app já
pode ter aberto."""

from __future__ import annotations

import contextlib
import gzip
import hashlib
import json
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from polinvest import __version__
from polinvest.data.store import DataStore

REPO = "rebpoli/polinvest"
RELEASE_TAG = "base-dados"
MANIFEST_URL = f"https://github.com/{REPO}/releases/download/{RELEASE_TAG}/manifest.json"
FORMAT = 1  # muda quando o arquivo deixar de ser compatível com versões anteriores do app
# tabelas que são do usuário ou desta instalação, nunca da base pronta
LOCAL_TABLES = {"asset_access", "raw_files", "fund_override"}
# fontes de cada parte da base (vão no manifesto, para quem baixa saber a origem)
SOURCES = {
    "Banco Central (SGS)": "séries de juros, inflação e câmbio",
    "B3": "índices, cotações históricas (COTAHIST) e proventos",
    "ANBIMA": "índices IMA, IRF-M, IDKA, IHFA",
    "Tesouro Transparente": "preços e taxas do Tesouro Direto",
    "CVM (dados abertos)": "cotas, cadastro, lâminas, carteiras e regulamentos dos fundos",
    "Yahoo Finance, Bitstamp": "OHLC dos indicadores do painel",
}

Say = Callable[[str], None]


@dataclass
class Manifest:
    format: int
    built_at: str
    app_version: str
    file: str
    size: int
    sha256: str
    data_until: str
    tables: dict[str, int]
    sources: dict[str, str]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Manifest:
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in d.items() if k in known})


def _tables(con: Any, schema: str) -> list[str]:
    rows = con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE database_name = ? AND schema_name = 'main'",
        [schema],
    ).fetchall()
    return sorted(str(r[0]) for r in rows)


def _sql_path(path: Path) -> str:
    """Caminho dentro de aspas simples no SQL (ex.: pasta de usuário com apóstrofo)."""
    return str(path).replace("'", "''")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --- montagem ---------------------------------------------------------------------------------
def build(store: DataStore, out_dir: Path, say: Say = print) -> Manifest:
    """Copia as tabelas de dados de ``store`` para ``out_dir/polinvest-base.duckdb.gz`` e escreve
    ``manifest.json``. A base de origem já deve estar atualizada."""
    out_dir.mkdir(parents=True, exist_ok=True)
    plain = out_dir / "polinvest-base.duckdb"
    for p in (plain, plain.with_suffix(".duckdb.wal")):
        p.unlink(missing_ok=True)
    with DataStore(plain):
        pass  # cria o esquema do app (chaves e índices iguais aos da base local)
    con = store.con
    con.execute(f"ATTACH '{_sql_path(plain)}' AS semente")
    counts: dict[str, int] = {}
    try:
        for t in _tables(con, "semente"):
            if t in LOCAL_TABLES or t not in _tables(con, _main_name(con)):
                continue
            say(f"Base pronta: copiando {t}…")
            con.execute(f'INSERT INTO semente.main."{t}" BY NAME SELECT * FROM "{t}"')
            row = con.execute(f'SELECT count(*) FROM semente.main."{t}"').fetchone()
            counts[t] = int(row[0]) if row else 0
    finally:
        con.execute("DETACH semente")
    until = max(
        (d for d in (store.b3_range()[1], *(s.last_date for s in store.status())) if d),
        default=None,
    )
    say("Base pronta: comprimindo…")
    # nome com a data: o manifesto novo só aponta para um arquivo já publicado por inteiro
    gz = out_dir / f"polinvest-base-{datetime.now(UTC):%Y%m%d}.duckdb.gz"
    with plain.open("rb") as src, gzip.open(gz, "wb", compresslevel=6) as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    plain.unlink()
    manifest = Manifest(
        format=FORMAT,
        built_at=datetime.now(UTC).isoformat(timespec="seconds"),
        app_version=__version__,
        file=gz.name,
        size=gz.stat().st_size,
        sha256=_sha256(gz),
        data_until=until.isoformat() if until else "",
        tables=counts,
        sources=SOURCES,
    )
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest.__dict__, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    say(f"Base pronta: {manifest.size / 1e6:.0f} MB, dados até {manifest.data_until}")
    return manifest


def _main_name(con: Any) -> str:
    row = con.execute("SELECT current_database()").fetchone()
    return str(row[0]) if row else "main"


# --- instalação -------------------------------------------------------------------------------
def fetch_manifest(url: str = MANIFEST_URL, client: httpx.Client | None = None) -> Manifest:
    with contextlib.ExitStack() as stack:
        http = client or stack.enter_context(httpx.Client(follow_redirects=True, timeout=30))
        resp = http.get(url)
        resp.raise_for_status()
        data = resp.json()
    # formato primeiro: um formato novo pode ter outros campos
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        got = data.get("format") if isinstance(data, dict) else "?"
        raise ValueError(f"base pronta em formato {got}; este app lê o {FORMAT}")
    return Manifest.from_dict(data)


DOWNLOAD_ATTEMPTS = 8


def download(
    manifest: Manifest,
    dest: Path,
    say: Say = print,
    base_url: str = MANIFEST_URL.rsplit("/", 1)[0],
    client: httpx.Client | None = None,
) -> Path:
    """Baixa o arquivo da base pronta (com progresso) e confere o SHA-256. Conexão caiu no meio
    (comum em arquivos grandes): continua de onde parou (HTTP Range), algumas vezes."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    part.unlink(missing_ok=True)
    url = f"{base_url}/{manifest.file}"
    last = -1
    with contextlib.ExitStack() as stack:
        http = client or stack.enter_context(httpx.Client(follow_redirects=True, timeout=60))
        for attempt in range(DOWNLOAD_ATTEMPTS):
            got = part.stat().st_size if part.exists() else 0
            if manifest.size and got >= manifest.size:
                break
            headers = {"Range": f"bytes={got}-"} if got else {}
            try:
                with http.stream("GET", url, headers=headers) as resp:
                    resp.raise_for_status()
                    if got and resp.status_code != 206:
                        got = 0  # o servidor ignorou o Range: recomeça
                    with part.open("ab" if got else "wb") as f:
                        for chunk in resp.iter_bytes():  # grava o que chegar, sem esperar 1 MB
                            f.write(chunk)
                            got += len(chunk)
                            pct = int(100 * got / manifest.size) if manifest.size else 0
                            if pct // 5 != last:
                                last = pct // 5
                                say(f"Base pronta: {got / 1e6:.0f} de "
                                    f"{manifest.size / 1e6:.0f} MB ({pct}%)")  # fmt: skip
                break
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                if attempt == DOWNLOAD_ATTEMPTS - 1:
                    raise
                say(f"Base pronta: conexão interrompida ({type(exc).__name__}); continuando…")
                time.sleep(min(2**attempt, 30))
    if _sha256(part) != manifest.sha256:
        part.unlink(missing_ok=True)
        raise ValueError("base pronta corrompida no download (SHA-256 não confere)")
    part.replace(dest)
    return dest


def load_into(store: DataStore, gz: Path, say: Say = print) -> dict[str, int]:
    """Copia as tabelas da base pronta para ``store`` (só as que estão vazias na base local)."""
    plain = gz.with_suffix("")  # .duckdb
    say("Base pronta: descomprimindo…")
    with gzip.open(gz, "rb") as src, plain.open("wb") as dst:
        shutil.copyfileobj(src, dst, 1 << 20)
    con = store.con
    copied: dict[str, int] = {}
    con.execute(f"ATTACH '{_sql_path(plain)}' AS semente (READ_ONLY)")
    try:
        local = set(_tables(con, _main_name(con)))
        keyed_tables = {
            str(r[0])
            for r in con.execute(
                "SELECT DISTINCT table_name FROM duckdb_constraints() "
                "WHERE database_name = ? AND constraint_type = 'PRIMARY KEY'",
                [_main_name(con)],
            ).fetchall()
        }
        for t in _tables(con, "semente"):
            if t in LOCAL_TABLES or t not in local:
                continue
            row = con.execute(f'SELECT count(*) FROM "{t}"').fetchone()
            has_rows = bool(row and row[0])
            keyed = t in keyed_tables
            if has_rows and not keyed:
                continue  # sem chave para conferir repetidos: a base local prevalece
            say(f"Base pronta: carregando {t}…")
            # com chave: o que a base local já tem (ex.: série que um gráfico baixou enquanto a
            # base pronta chegava) fica como está
            verb = "INSERT OR IGNORE" if keyed else "INSERT"
            con.execute(f'{verb} INTO "{t}" BY NAME SELECT * FROM semente.main."{t}"')
            row = con.execute(f'SELECT count(*) FROM "{t}"').fetchone()
            copied[t] = int(row[0]) if row else 0
    finally:
        con.execute("DETACH semente")
        plain.unlink(missing_ok=True)
    return copied


def install(store: DataStore, say: Say = print, url: str = MANIFEST_URL) -> Manifest:
    """Baixa e carrega a base pronta numa base local vazia. Falha → levanta (o app então baixa
    das fontes, como antes)."""
    say("Base pronta: consultando a versão mais recente…")
    manifest = fetch_manifest(url)
    gz = store.path.parent / "raw" / "base-pronta" / manifest.file
    try:
        download(manifest, gz, say, base_url=url.rsplit("/", 1)[0])
        load_into(store, gz, say)
    finally:
        gz.unlink(missing_ok=True)
    say(f"Base pronta carregada (dados até {manifest.data_until}); atualizando o que mudou…")
    return manifest


# --- regulamentos (taxas lidas dos documentos da CVM): arquivo à parte -----------------------
# Ler o regulamento de cada um dos ~18 mil fundos leva umas 12 h (a CVM limita o ritmo): longo
# demais para o GitHub Actions e para a atualização de cada usuário. O robô roda numa máquina
# (``polinvest data regulamentos``), o resultado vira um arquivo pequeno (Parquet, ~0,6 MB) que
# fica no próprio repositório (``dados/``, atualizado por commit), e cada instalação só o baixa e
# junta ao que já tem. O trecho do documento (``excerpt``, só para conferência) não vai: é o
# que faria o arquivo pesar ~5 MB.
REG_FILE = "regulamentos.parquet"
REG_REPO_PATH = f"dados/{REG_FILE}"
REG_URL = f"https://raw.githubusercontent.com/{REPO}/main/{REG_REPO_PATH}"
REG_SKIP = ("excerpt",)


def build_regulations(store: DataStore, out_dir: Path) -> tuple[Path, int]:
    """Grava os regulamentos já consultados em ``out_dir/regulamentos.parquet``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / REG_FILE
    path.unlink(missing_ok=True)
    con = store.con
    con.execute(
        f"COPY (SELECT * EXCLUDE ({', '.join(REG_SKIP)}) FROM fund_regdoc "
        f"WHERE checked_at IS NOT NULL ORDER BY fund_id) "
        f"TO '{_sql_path(path)}' (FORMAT parquet, COMPRESSION zstd)"
    )
    rows = con.execute(f"SELECT count(*) FROM read_parquet('{_sql_path(path)}')").fetchone()
    return path, int(rows[0]) if rows else 0


def merge_regulations(store: DataStore, path: Path) -> int:
    """Junta o arquivo de regulamentos à base: entra o que falta e o que foi consultado depois
    do que já está aqui (a leitura mais nova vale). Devolve quantos fundos mudaram."""
    con = store.con
    src = f"read_parquet('{_sql_path(path)}')"
    cols = [r[0] for r in con.execute("DESCRIBE fund_regdoc").fetchall()]
    have = {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM {src}").fetchall()}
    # coluna que o arquivo não traz (ex.: o trecho do documento): fica vazia
    sel = ", ".join(f'p."{c}"' if c in have else f'NULL AS "{c}"' for c in cols)
    newer = (
        f"SELECT {sel} FROM {src} p LEFT JOIN fund_regdoc r ON r.fund_id = p.fund_id "
        "WHERE r.fund_id IS NULL OR p.checked_at > r.checked_at"
    )
    row = con.execute(f"SELECT count(*) FROM ({newer})").fetchone()
    n = int(row[0]) if row else 0
    if n:
        con.execute(f"INSERT OR REPLACE INTO fund_regdoc {newer}")
    return n
