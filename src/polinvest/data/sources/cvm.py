"""CVM (dados abertos): fundos de investimento.

- Informe diário: cota, patrimônio líquido e cotistas de cada fundo/classe, por dia útil.
  ``DADOS/inf_diario_fi_AAAAMM.zip`` (desde 2021, mensal, ~10 MB) e
  ``DADOS/HIST/inf_diario_fi_AAAA.zip`` (2000–2020, anual, 70–90 MB).
  Dois formatos: antes da Resolução CVM 175 (``CNPJ_FUNDO``) e depois (``CNPJ_FUNDO_CLASSE``,
  ``ID_SUBCLASSE``). O identificador local é o CNPJ só com dígitos, mais ``-subclasse`` quando há.
- Cadastro: ``registro_fundo_classe.zip`` (CVM 175: classe ANBIMA, benchmark, público, gestor) e
  ``cad_fi.csv`` (formato antigo, inclusive fundos cancelados e taxa de administração).
- Lâmina: ``lamina_fi_AAAAMM.zip`` traz só as lâminas enviadas no mês; a base guarda a mais
  recente de cada fundo (objetivo, política, risco 1–5, taxas, aplicação mínima, prazos).

Fundos exclusivos (no máximo 1 cotista no mês) ficam de fora do informe diário: não estão
disponíveis ao público e ocupam metade do arquivo. Exceção: fundos de **previdência** (FIE) têm
a seguradora como cotista única, mas é neles que o público investe via PGBL/VGBL.
"""

from __future__ import annotations

import io
import re
import tempfile
import zipfile
from collections.abc import Iterable
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd

from polinvest.data.download import InvalidContent

BASE = "https://dados.cvm.gov.br/dados/FI/"
# nome ou classificação de fundo de previdência (aberto ao público via plano PGBL/VGBL)
PREV_PATTERN = r"\bPREV|PREVID|\bFIE\b|\bVGBL|\bPGBL"
FIRST_YEAR = 2000
DEFAULT_FIRST_YEAR = 2015
MONTHLY_SINCE = 2021  # antes disso, arquivos anuais em HIST/
REGISTRY_URL = BASE + "CAD/DADOS/registro_fundo_classe.zip"
LEGACY_URL = BASE + "CAD/DADOS/cad_fi.csv"


def daily_url(year: int, month: int | None = None) -> str:
    if month is None:
        return f"{BASE}DOC/INF_DIARIO/DADOS/HIST/inf_diario_fi_{year}.zip"
    return f"{BASE}DOC/INF_DIARIO/DADOS/inf_diario_fi_{year}{month:02d}.zip"


def lamina_url(year: int, month: int) -> str:
    return f"{BASE}DOC/LAMINA/DADOS/lamina_fi_{year}{month:02d}.zip"


def expect_zip(content: bytes) -> None:
    if not content.startswith(b"PK"):
        raise InvalidContent(f"não é ZIP: {content[:60]!r}")


def expect_csv(content: bytes) -> None:
    if b";" not in content[:400] or content.lstrip().startswith(b"<"):
        raise InvalidContent(f"não é CSV: {content[:60]!r}")


def _extract(content: bytes, tmp: Path, prefix: str) -> list[Path]:
    """Extrai os CSV do zip (convertendo para UTF-8) e devolve os caminhos."""
    out = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        for name in zf.namelist():
            if not name.lower().endswith(".csv") or not Path(name).name.startswith(prefix):
                continue
            path = tmp / Path(name).name
            with zf.open(name) as src, path.open("w", encoding="utf-8") as dst:
                for raw in io.TextIOWrapper(src, encoding="latin-1", newline=""):
                    dst.write(raw)
            out.append(path)
    return out


_DAILY_SQL = """
WITH raw AS (
    SELECT * FROM read_csv(?, delim=';', header=true, all_varchar=true, union_by_name=true,
                           quote='"', ignore_errors=true)
), norm AS (
    SELECT
        regexp_replace(coalesce(CNPJ_FUNDO_CLASSE, CNPJ_FUNDO), '[^0-9]', '', 'g')
            || CASE WHEN coalesce(ID_SUBCLASSE, '') <> '' THEN '-' || ID_SUBCLASSE ELSE '' END AS fund_id,
        CAST(DT_COMPTC AS DATE)                AS date,
        TRY_CAST(VL_QUOTA AS DOUBLE)           AS quota,
        TRY_CAST(VL_PATRIM_LIQ AS DOUBLE)      AS pl,
        TRY_CAST(NR_COTST AS INTEGER)          AS holders,
        TRY_CAST(CAPTC_DIA AS DOUBLE)          AS inflow,
        TRY_CAST(RESG_DIA AS DOUBLE)           AS outflow
    FROM raw
), kept AS (
    SELECT *, max(holders) OVER (PARTITION BY fund_id, date_trunc('month', date)) AS max_holders
    FROM norm WHERE quota > 0
)
SELECT fund_id, date, quota, pl, holders, inflow, outflow
FROM kept
WHERE max_holders >= 2
   OR split_part(fund_id, '-', 1) IN (SELECT id FROM keep_ids)  -- junção por hash, não lista
"""


def _union_columns(paths: list[Path]) -> None:
    """Arquivos antigos não têm CNPJ_FUNDO_CLASSE/ID_SUBCLASSE e vice-versa: o SQL usa as
    duas; acrescenta as colunas ausentes como vazias no cabeçalho de cada arquivo."""
    wanted = ["CNPJ_FUNDO", "CNPJ_FUNDO_CLASSE", "ID_SUBCLASSE"]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        head, _, body = text.partition("\n")
        cols = head.strip().split(";")
        missing = [c for c in wanted if c not in cols]
        if missing:
            pad = ";" * len(missing)
            lines = body.splitlines()
            path.write_text(
                ";".join(cols + missing)
                + "\n"
                + "\n".join(line + pad for line in lines if line)
                + "\n",
                encoding="utf-8",
            )


def parse_daily(content: bytes, keep: Iterable[str] = ()) -> pd.DataFrame:
    """ZIP do informe diário (mensal ou anual) → uma linha por fundo e dia.
    `keep`: CNPJs mantidos mesmo com 1 cotista (fundos de previdência: o cotista é a seguradora)."""
    with tempfile.TemporaryDirectory() as tmp:
        paths = _extract(content, Path(tmp), "inf_diario")
        if not paths:
            raise InvalidContent("ZIP sem CSV de informe diário")
        _union_columns(paths)
        con = duckdb.connect()
        try:
            con.register("keep_ids", pd.DataFrame({"id": sorted(set(keep))}, dtype=str))
            return con.execute(_DAILY_SQL, [[str(p) for p in paths]]).df()
        finally:
            con.close()


def _digits(s: pd.Series) -> pd.Series:
    return s.fillna("").astype(str).str.replace(r"[^0-9]", "", regex=True)


def parse_registry(registry_zip: bytes, legacy_csv: bytes | None = None) -> pd.DataFrame:
    """Cadastro unificado: classes (CVM 175) + cadastro antigo para o que faltar."""
    with zipfile.ZipFile(io.BytesIO(registry_zip)) as zf:

        def read(name: str) -> pd.DataFrame:
            return pd.read_csv(
                zf.open(name), sep=";", encoding="latin-1", dtype=str, on_bad_lines="skip"
            )

        classes = read("registro_classe.csv")
        funds = read("registro_fundo.csv")
    funds = funds[["ID_Registro_Fundo", "Gestor", "Administrador", "Tipo_Fundo"]]
    df = classes.merge(funds, on="ID_Registro_Fundo", how="left")
    out = pd.DataFrame({
        "fund_id": _digits(df["CNPJ_Classe"]),
        "name": df["Denominacao_Social"].str.strip(),
        "kind": df["Tipo_Classe"],
        "classe": df["Classificacao"],
        "classe_anbima": df["Classificacao_Anbima"],
        "benchmark": df["Indicador_Desempenho"],
        "publico": df["Publico_Alvo"],
        "exclusivo": df["Exclusivo"].eq("S"),
        "condominio": df["Forma_Condominio"],
        "situacao": df["Situacao"],
        "gestor": df["Gestor"],
        "administrador": df["Administrador"],
        "inicio": pd.to_datetime(df["Data_Inicio"], errors="coerce").dt.date,
        "pl": pd.to_numeric(df["Patrimonio_Liquido"], errors="coerce"),
        "taxa_adm": float("nan"),
        "taxa_perf": None,
        "source": "registro CVM 175",
    })  # fmt: skip
    if legacy_csv:
        old = pd.read_csv(
            io.BytesIO(legacy_csv), sep=";", encoding="latin-1", dtype=str, on_bad_lines="skip"
        )
        legacy = pd.DataFrame({
            "fund_id": _digits(old["CNPJ_FUNDO"]),
            "name": old["DENOM_SOCIAL"].str.strip(),
            "kind": old["TP_FUNDO"],
            "classe": old["CLASSE"],
            "classe_anbima": old.get("CLASSE_ANBIMA"),
            "benchmark": old["RENTAB_FUNDO"],
            "publico": old["PUBLICO_ALVO"],
            "exclusivo": old["FUNDO_EXCLUSIVO"].eq("S"),
            "condominio": old["CONDOM"],
            "situacao": old["SIT"],
            "gestor": old["GESTOR"],
            "administrador": old["ADMIN"],
            "inicio": pd.to_datetime(old["DT_INI_ATIV"], errors="coerce").dt.date,
            "pl": pd.to_numeric(old["VL_PATRIM_LIQ"], errors="coerce"),
            "taxa_adm": pd.to_numeric(old["TAXA_ADM"], errors="coerce"),
            "taxa_perf": old["TAXA_PERFM"],
            "source": "cadastro antigo",
        })  # fmt: skip
        fees = legacy.drop_duplicates("fund_id", keep="last").set_index("fund_id")["taxa_adm"]
        out["taxa_adm"] = out["fund_id"].map(fees)
        legacy = legacy[~legacy["fund_id"].isin(out["fund_id"])]
        out = pd.concat([out, legacy], ignore_index=True)
    out = out[out["fund_id"].str.len() > 0]
    return out.drop_duplicates("fund_id", keep="first").reset_index(drop=True)


LAMINA_COLUMNS = {
    "NM_FANTASIA": "fantasy_name", "ENDER_ELETRONICO": "site", "PUBLICO_ALVO": "publico",
    "OBJETIVO": "objetivo", "POLIT_INVEST": "politica", "CLASSE_RISCO_ADMIN": "risco",
    "TAXA_ADM": "taxa_adm", "TAXA_ADM_MAX": "taxa_adm_max", "TAXA_PERFM": "taxa_perf",
    "TAXA_ENTR": "taxa_entrada", "TAXA_SAIDA": "taxa_saida", "INVEST_INICIAL_MIN": "aplic_min",
    "QT_DIA_CONVERSAO_COTA_RESGATE": "dias_cotizacao", "QT_DIA_PAGTO_RESGATE": "dias_pagamento",
    "QT_DIA_CAREN": "carencia", "PR_PL_ATIVO_CRED_PRIV": "pct_credito_privado",
    "PR_PL_ATIVO_EXTERIOR": "pct_exterior", "PR_PL_ALAVANC": "pct_alavancagem",
    "INDICE_REFER": "indice_ref", "PR_RENTAB_FUNDO_5ANO": "rent_5anos",
    "PR_VARIACAO_INDICE_REFER_5ANO": "ref_5anos", "QT_ANO_PERDA": "anos_perda",
    "REMUN_DISTRIB": "remun_distribuidor", "CONFLITO_VENDA": "conflito_venda",
}  # fmt: skip


def parse_lamina(content: bytes) -> pd.DataFrame:
    """ZIP da lâmina mensal → uma linha por fundo (as lâminas enviadas naquele mês)."""
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = next((n for n in zf.namelist() if Path(n).name.startswith("lamina_fi_2")), None)
        if name is None:
            raise InvalidContent("ZIP sem lamina_fi_AAAAMM.csv")
        df = pd.read_csv(zf.open(name), sep=";", encoding="latin-1", dtype=str, on_bad_lines="skip")
    sub = df.get("ID_SUBCLASSE", pd.Series("", index=df.index)).fillna("")
    out = pd.DataFrame({
        "fund_id": _digits(df.get("CNPJ_FUNDO_CLASSE", df.get("CNPJ_FUNDO"))) + sub.map(lambda s: f"-{s}" if s else ""),
        "date": pd.to_datetime(df["DT_COMPTC"], errors="coerce").dt.date,
    })  # fmt: skip
    for src, dst in LAMINA_COLUMNS.items():
        out[dst] = df.get(src)
    for col in ("risco", "taxa_adm", "taxa_adm_max", "taxa_entrada", "taxa_saida", "aplic_min",
                "dias_cotizacao", "dias_pagamento", "carencia", "pct_credito_privado", "pct_exterior",
                "pct_alavancagem", "rent_5anos", "ref_5anos", "anos_perda"):  # fmt: skip
        out[col] = pd.to_numeric(out[col].astype(str).str.replace(",", "."), errors="coerce")
    return (
        out.dropna(subset=["date"]).drop_duplicates("fund_id", keep="last").reset_index(drop=True)
    )


def months_between(first: date, last: date) -> list[tuple[int, int]]:
    out, y, m = [], first.year, first.month
    while (y, m) <= (last.year, last.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


# --- Extrato anual (dados cadastrais e regras de cada fundo; ~13 mil fundos por ano) -------------
HISTORY_URL = f"{BASE}CAD/DADOS/cad_fi_hist.zip"
_PCT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")
_BARE = re.compile(r"\s*(\d+(?:[.,]\d+)?)\s*(%\s*(a\.?\s*a\.?)?)?\s*")


def fee_from_text(text: str) -> float | None:
    """Taxa em texto livre do cadastro: "0,05", "1,5% a.a.", "mínimo R$ 25.000,00: 0,40% a.a, ...".
    Usa o primeiro percentual (a faixa cheia, quando há escalonamento por PL); sem percentual,
    só aceita um número sozinho. Valores em reais (mínimos anuais) não viram taxa."""
    if not isinstance(text, str) or not text.strip():
        return None
    m = _BARE.fullmatch(text) or _PCT.search(text)
    if m is None:
        return None
    value = float(m.group(1).replace(",", "."))
    return value if 0 <= value <= MAX_FEE else None


def parse_fee_history(content: bytes) -> pd.DataFrame:
    """Histórico do cadastro (cad_fi_hist.zip): a taxa de administração e de performance mais
    recentes de cada fundo e desde quando valem. Cobre fundos que saíram do cad_fi.csv ao se
    adaptar à RCVM 175 (o cadastro novo não traz taxas)."""
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        adm = pd.read_csv(
            zf.open("cad_fi_hist_taxa_adm.csv"), sep=";", encoding="latin-1", dtype=str
        )
        perf = pd.read_csv(
            zf.open("cad_fi_hist_taxa_perfm.csv"), sep=";", encoding="latin-1", dtype=str
        )
    adm["fund_id"] = adm["CNPJ_FUNDO"].str.replace(r"\D", "", regex=True)
    adm["desde"] = pd.to_datetime(adm["DT_INI_TAXA_ADM"], errors="coerce")
    num = pd.to_numeric(adm["TAXA_ADM"], errors="coerce")
    txt = adm["INF_TAXA_ADM"].map(fee_from_text).astype(float)
    adm["taxa_adm"] = num.where(num.notna() & (num <= MAX_FEE), txt)
    adm["taxa_texto"] = num.isna() & txt.notna()
    adm = adm.dropna(subset=["taxa_adm"]).sort_values(["fund_id", "desde"])
    out = adm.drop_duplicates("fund_id", keep="last")[
        ["fund_id", "taxa_adm", "desde", "taxa_texto"]
    ]
    perf["fund_id"] = perf["CNPJ_FUNDO"].str.replace(r"\D", "", regex=True)
    perf["d"] = pd.to_datetime(perf["DT_INI_TAXA_PERFM"], errors="coerce")
    perf["v"] = pd.to_numeric(perf["VL_TAXA_PERFM"], errors="coerce")
    perf = (
        perf.dropna(subset=["v"])
        .sort_values(["fund_id", "d"])
        .drop_duplicates("fund_id", keep="last")
    )
    out = out.merge(
        perf.set_index("fund_id")["v"].rename("taxa_perf"),
        left_on="fund_id",
        right_index=True,
        how="left",
    )
    out["desde"] = out["desde"].dt.date
    return out.reset_index(drop=True)[["fund_id", "taxa_adm", "taxa_perf", "desde", "taxa_texto"]]


def extrato_url(year: int) -> str:
    return f"{BASE}DOC/EXTRATO/DADOS/extrato_fi_{year}.csv"


EXTRATO_COLUMNS = [
    "fund_id", "date", "condominio", "dias_resgate", "dias_conversao", "carencia", "tipo_dia",
    "taxa_adm", "taxa_perf", "aplic_min", "cred_priv", "max_cred_priv", "exterior", "max_exterior",
]  # fmt: skip
MAX_FEE = (
    10.0  # % a.a.; valores acima disso no extrato são em R$ (fundos fechados) e são descartados
)


def parse_extrato(content: bytes) -> pd.DataFrame:
    """CSV do extrato anual → uma linha por fundo (a mais recente do arquivo)."""
    df = pd.read_csv(
        io.BytesIO(content), sep=";", encoding="latin-1", dtype=str, on_bad_lines="skip"
    )
    cnpj = df.get("CNPJ_FUNDO_CLASSE", df.get("CNPJ_FUNDO"))
    if cnpj is None:
        raise InvalidContent("extrato sem coluna de CNPJ")

    def num(col: str) -> pd.Series:
        return pd.to_numeric(df.get(col, pd.Series(index=df.index, dtype=str)), errors="coerce")

    def flag(col: str) -> pd.Series:
        return df.get(col, pd.Series("", index=df.index)).fillna("").str.upper().str.startswith("S")

    fee = num("TAXA_ADM")
    out = pd.DataFrame({
        "fund_id": _digits(cnpj),
        "date": pd.to_datetime(df["DT_COMPTC"], errors="coerce").dt.date,
        "condominio": df.get("CONDOM", pd.Series("", index=df.index)).fillna("").str.title(),
        # prazo do pedido até o dinheiro (meta_extrato_fi: "contado a partir da data do pedido")
        "dias_resgate": num("QT_DIA_PAGTO_RESGATE").fillna(num("QT_DIA_CONVERSAO_COTA") + num("QT_DIA_PAGTO_COTA")),
        "dias_conversao": num("QT_DIA_CONVERSAO_COTA"),
        "carencia": num("QT_DIA_RESGATE_COTAS"),
        "tipo_dia": df.get("TP_DIA_PAGTO_RESGATE", pd.Series("", index=df.index)).fillna("").str.lower(),
        "taxa_adm": fee.where(fee <= MAX_FEE),
        "taxa_perf": df.get("TAXA_PERFM", pd.Series(index=df.index, dtype=str)),
        "aplic_min": num("APLIC_MIN"),
        "cred_priv": flag("ATIVO_CRED_PRIV"),
        "max_cred_priv": num("APLIC_MAX_ATIVO_CRED_PRIV"),
        "exterior": flag("INVEST_EXTERIOR"),
        "max_exterior": num("APLIC_MAX_ATIVO_EXTERIOR"),
    })  # fmt: skip
    out = out[(out["fund_id"].str.len() > 0) & out["date"].notna()]
    return out.sort_values("date").drop_duplicates("fund_id", keep="last").reset_index(drop=True)


# --- Carteira (CDA: Composição e Diversificação das Aplicações; mensal, todos os fundos) --------
# Um zip por mês com 8 blocos (BLC_1..8) + posições confidenciais + PL. Cada linha é um ativo
# da carteira com valor de mercado. A leitura é 100% determinística: o tipo do ativo vem do
# bloco e do campo TP_APLIC, sem interpretação de texto livre.
def cda_url(year: int, month: int) -> str:
    return f"{BASE}DOC/CDA/DADOS/cda_fi_{year}{month:02d}.zip"


# grupos de exposição (ordem de exibição)
CDA_BUCKETS = {
    "SOB": "Títulos públicos e compromissadas",
    "BAN": "Bancos (CDB, LF, DPGE)",
    "CRED": "Crédito privado (debêntures, CRI/CRA, FIDC)",
    "ACOES": "Ações e BDRs",
    "EXT": "Exterior",
    "CAIXA": "Caixa",
    "FUNDO": "Outros fundos (sem carteira aberta)",
    "CONF": "Posições confidenciais",
    "OUTRO": "Outros",
}
_PRIVATE_FUND = r"DIREITOS CREDIT|\bFIDC\b|\bCRI\b|\bCRA\b|INFRA|DEB[EÊ]NTURE|CR[EÉ]DITO PRIVADO"
_TPF_SHORT = {
    "LETRAS FINANCEIRAS DO TESOURO": "LFT", "LETRAS DO TESOURO NACIONAL": "LTN",
    "NOTAS DO TESOURO NACIONAL - SERIE B": "NTN-B", "NOTAS DO TESOURO NACIONAL - SERIE F": "NTN-F",
    "NOTAS DO TESOURO NACIONAL - SERIE C": "NTN-C", "NOTAS DO TESOURO NACIONAL - SERIE B PRINCIPAL": "NTN-B Principal",
}  # fmt: skip


def _tpf_key(name: str) -> str:
    """'NOTAS DO TESOURO NACIONAL - SERIE B' e 'NOTAS DO TESOURO NACIONAL SERIE B' → mesma chave."""
    return " ".join(re.sub(r"[^A-Z ]", " ", name.upper()).split())


_TPF_KEYS = {_tpf_key(k): v for k, v in _TPF_SHORT.items()}


def _bucket(block: int, aplic: str, ativo: str) -> str | None:
    """Grupo de exposição de uma posição (None = não entra: derivativos, a pagar/receber...)."""
    a = aplic.lower()
    if "compromissada" in a:
        return "SOB" if "públic" in ativo.lower() or not ativo else "CRED"
    if "títulos públicos" in a:
        return "SOB"
    if block == 2 or "cotas de fundo" in a:
        return "FUNDO"
    if block == 5 or "depósitos a prazo" in a:
        return "BAN"
    if block == 6 or a.startswith("debêntures") or "crédito privado" in a or "agronegócio" in a:
        return "CRED"
    if "valores mobiliários" in a and "oferta" in a:
        return "CRED"
    if block == 7 or "exterior" in a:
        return "EXT"
    if a.startswith("ações") or "depository" in a or "recibo de depósito" in a:
        return "ACOES"
    if "disponibilidades" in a:
        return "CAIXA"
    if "outras aplicações" in a:
        return "OUTRO"
    return None  # derivativos, termo, empréstimo de ações tomado, valores a pagar/receber, swaps


_LABEL_COLS = (
    "TP_APLIC", "TP_TITPUB", "DT_VENC", "NM_FUNDO_CLASSE_SUBCLASSE_COTA", "CD_ATIVO",
    "DS_ATIVO", "TP_ATIVO", "EMISSOR", "DS_ATIVO_EXTERIOR",
)  # fmt: skip


def _label(block: int, row: dict[str, str]) -> str:
    g = row.get
    if block == 1:
        if "ompromissada" in (g("TP_APLIC") or ""):
            return "Compromissada (títulos públicos)"
        raw = g("TP_TITPUB") or ""
        name = _TPF_KEYS.get(_tpf_key(raw), raw or "Título público")
        venc = (g("DT_VENC") or "")[:4]
        return f"{name} {venc}".strip()
    if block == 2:
        return g("NM_FUNDO_CLASSE_SUBCLASSE_COTA") or "Fundo"
    if block == 4:
        return g("CD_ATIVO") or g("DS_ATIVO") or g("TP_ATIVO") or "Ativo"
    if block in (5, 6):
        return f"{g('TP_ATIVO') or 'Título'} {g('EMISSOR') or ''}".strip()
    if block == 7:
        return g("EMISSOR") or g("DS_ATIVO_EXTERIOR") or "Ativo no exterior"
    return g("DS_ATIVO") or g("TP_APLIC") or "Outros"


def parse_cda(content: bytes) -> pd.DataFrame:
    """Zip mensal da CDA → posições: fund_id, date, bucket, label, child (CNPJ do fundo investido)
    e value (valor de mercado, R$). Posições de um mesmo ativo são somadas."""
    frames = []
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        for name in zf.namelist():
            stem = Path(name).name.upper()
            if stem.startswith("CDA_FI_BLC_"):
                block = int(stem.split("_")[3])
            elif stem.startswith("CDA_FI_CONFID"):
                block = 0
            else:
                continue  # PL e cda_fie (FII/FIDC: outra estrutura)
            with zf.open(name) as fh:
                df = pd.read_csv(
                    fh, sep=";", encoding="latin-1", dtype=str, on_bad_lines="skip",
                    keep_default_na=False,
                )  # fmt: skip
            if df.empty or "CNPJ_FUNDO_CLASSE" not in df:
                continue
            value = pd.to_numeric(df["VL_MERC_POS_FINAL"], errors="coerce")
            aplic = df.get("TP_APLIC", pd.Series("", index=df.index))
            ativo = df.get("TP_ATIVO", pd.Series("", index=df.index))
            bucket: list[str | None]
            if block == 0:
                bucket = [_bucket(0, a, "") or "CONF" for a in aplic]  # o grupo é conhecido
                label = ["Posição confidencial (" + a + ")" for a in aplic]
            else:
                bucket = [_bucket(block, a, t) for a, t in zip(aplic, ativo, strict=True)]
                # só as colunas do rótulo: converter o arquivo inteiro em dicts levava ~15 s/mês
                cols = [c for c in _LABEL_COLS if c in df.columns]
                label = [_label(block, r) for r in df[cols].to_dict("records")]
            child = (
                _digits(df["CNPJ_FUNDO_CLASSE_COTA"])
                if "CNPJ_FUNDO_CLASSE_COTA" in df
                else pd.Series("", index=df.index)
            )
            frames.append(pd.DataFrame({
                "fund_id": _digits(df["CNPJ_FUNDO_CLASSE"]), "date": df["DT_COMPTC"],
                "bucket": bucket, "label": label, "child": child, "value": value,
            }))  # fmt: skip
    if not frames:
        raise InvalidContent("zip da CDA sem blocos de carteira")
    out = pd.concat(frames, ignore_index=True)
    out = out[out["bucket"].notna() & (out["value"] > 0) & (out["fund_id"].str.len() > 0)]
    # fundo investido sem carteira na CDA (FIDC, FII...): pelo nome, crédito privado ou "outro fundo"
    fidc = (out["bucket"] == "FUNDO") & out["label"].str.upper().str.contains(_PRIVATE_FUND)
    out = out.assign(fidc_like=fidc)
    out["date"] = pd.to_datetime(out["date"], errors="coerce").dt.date
    return (
        out.groupby(["fund_id", "date", "bucket", "label", "child", "fidc_like"], as_index=False)[
            "value"
        ]
        .sum()
        .reset_index(drop=True)
    )
