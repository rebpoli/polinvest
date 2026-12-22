"""Universos e carteiras salvos pelo usuário (sessão Carteiras).

Fluxo: (1) o usuário define **universos** (conjuntos nomeados de ativos de interesse, com
subconjuntos opcionais); (2) monta carteiras à mão a partir de um universo; (3) o otimizador
procura as melhores carteiras no universo inteiro ou (4) num subconjunto escolhido; as aprovadas
voltam como carteiras do universo.

Ficam num arquivo JSON legível (``carteiras.json`` na pasta de dados), fora da base DuckDB: dá
para copiar, versionar ou editar à mão, e salvar não depende da base estar livre. A gravação é
atômica (arquivo temporário + troca), para um travamento não corromper a lista.

**Universos predefinidos** (``PREDEFINED``: só ETFs, PGBL XP, só índices) são definidos por uma
regra e recalculados da base a cada uso (``market/universe_rules.py``): não são gravados como lista
de ativos, só podem ser lidos (duplicar vira um universo comum, editável) e têm id estável
(``pre:…``), que as carteiras criadas neles guardam em ``universe_id``.
"""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

FILE_NAME = "carteiras.json"
VERSION = 1


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class Holding:
    key: str  # chave aceita por universe.load_panel (CDI, BOVA11, FI:<cnpj>…)
    weight: float  # fração (0,25 = 25%)
    label: str = ""  # rótulo guardado para mostrar a lista sem abrir a base
    group: str = ""  # classe (Caixa, Renda fixa, Ações Brasil…)


@dataclass
class Universe:
    name: str
    assets: list[Holding] = field(default_factory=list)  # weight não é usado (fica 0)
    subsets: dict[str, list[str]] = field(default_factory=dict)  # nome → chaves
    notes: str = ""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created: str = field(default_factory=_now)
    updated: str = field(default_factory=_now)
    # regra que define o universo (predefinido): {"tipo": "etfs"|"prev_xp"|"indices", …}; os
    # ativos vêm da base (universe_rules.resolve) e ``assets`` é só o último resultado, em memória
    rule: dict[str, Any] | None = None

    @property
    def predefined(self) -> bool:
        return self.rule is not None

    def asset_keys(self) -> list[str]:
        return [a.key for a in self.assets]

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d.pop("rule")  # só os universos comuns são gravados, e eles não têm regra
        return d

    @staticmethod
    def from_dict(d: dict[str, Any]) -> Universe:
        assets = [
            Holding(str(h["key"]), 0.0, str(h.get("label", "")), str(h.get("group", "")))
            for h in d.get("assets", [])
            if isinstance(h, dict) and h.get("key")
        ]
        subsets = {
            str(k): [str(x) for x in v]
            for k, v in (d.get("subsets") or {}).items()
            if isinstance(v, list)
        }
        u = Universe(str(d.get("name") or "Sem nome"), assets, subsets, str(d.get("notes", "")))
        for attr in ("id", "created", "updated"):
            if d.get(attr):
                setattr(u, attr, str(d[attr]))
        return u


@dataclass
class SavedPortfolio:
    name: str
    holdings: list[Holding] = field(default_factory=list)
    notes: str = ""
    universe_id: str = ""  # "" = sem universo
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created: str = field(default_factory=_now)
    updated: str = field(default_factory=_now)

    def weights(self) -> dict[str, float]:
        return {h.key: h.weight for h in self.holdings}

    def total(self) -> float:
        return sum(h.weight for h in self.holdings)

    def by_group(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for h in self.holdings:
            out[h.group or "Outros"] = out.get(h.group or "Outros", 0.0) + h.weight
        return out

    def copy(self, name: str | None = None) -> SavedPortfolio:
        return SavedPortfolio(
            name or self.name,
            [Holding(**asdict(h)) for h in self.holdings],
            self.notes,
            self.universe_id,
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> SavedPortfolio:
        holdings = [
            Holding(
                str(h["key"]),
                float(h.get("weight", 0.0)),
                str(h.get("label", "")),
                str(h.get("group", "")),
            )
            for h in d.get("holdings", [])
            if isinstance(h, dict) and h.get("key")
        ]
        p = SavedPortfolio(
            str(d.get("name") or "Sem nome"),
            holdings,
            str(d.get("notes", "")),
            str(d.get("universe_id", "")),
        )
        for attr in ("id", "created", "updated"):
            if d.get(attr):
                setattr(p, attr, str(d[attr]))
        return p


PREDEFINED_PREFIX = "pre:"


def predefined_universes() -> list[Universe]:
    """Universos definidos por regra (recalculados da base; só leitura)."""
    stamp = "2026-01-01T00:00:00"
    specs = [
        ("pre:etfs", "Só ETFs", {"tipo": "etfs", "min_anos": 1.0, "min_anos_otim": 3.0},
         "ETFs da B3: os curados (com índice de referência para alongar o histórico) e os mais "
         "negociados nos últimos 3 meses, com pelo menos 1 ano de cotações."),
        ("pre:prev_xp", "PGBL XP", {"tipo": "prev_xp", "min_anos": 0.0, "min_anos_otim": 1.0},
         "Fundos de previdência da XP: nome com uma palavra que começa por PREV (PREV, "
         "PREVIDÊNCIA, PREVIDENCIÁRIO…) e a palavra XP inteira (FLEXPREV não conta), em "
         "funcionamento e com cotas recentes; fundos MASTER ficam de fora (entra o FIC, que é o "
         "investível)."),
        ("pre:prev_xp_trend", "PGBL XP TREND",
         {"tipo": "prev_xp", "palavras": ["TREND"], "min_anos": 0.0, "min_anos_otim": 1.0},
         "Fundos de previdência da XP da família TREND: nome com uma palavra que começa por "
         "PREV, a palavra XP e a palavra TREND (inteiras), em funcionamento; MASTER fora."),
        ("pre:indices", "Só índices", {"tipo": "indices", "min_anos": 0.0, "min_anos_otim": 10.0},
         "Índices da base (Ibovespa, SMLL, IDIV, IFIX, família IMA, IRF-M, IDKA, IHFA, CDI, "
         "Selic). Índices não são investíveis diretamente e aqui não têm custos: são uma "
         "referência teórica."),
    ]  # fmt: skip
    return [
        Universe(name, [], {}, notes, uid, stamp, stamp, dict(rule))
        for uid, name, rule, notes in specs
    ]


class PortfolioLibrary:
    """Lista de carteiras salvas, com persistência em JSON.

    ``universes`` são os universos do usuário (gravados); ``predefined`` os definidos por regra
    (não gravados); ``all_universes()`` lista os dois, predefinidos primeiro."""

    def __init__(self, path: Path | None) -> None:
        self.path = path  # None = só em memória (testes)
        self.items: list[SavedPortfolio] = []
        self.universes: list[Universe] = []
        self.predefined: list[Universe] = predefined_universes()
        self.error = ""  # problema ao ler o arquivo (a lista começa vazia e o arquivo fica intacto)
        self.load()

    @staticmethod
    def default_path() -> Path:
        from polinvest.settings import data_dir

        return data_dir() / FILE_NAME

    def load(self) -> None:
        self.items = []
        self.universes = []
        self.error = ""
        if self.path is None or not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            self.items = [SavedPortfolio.from_dict(d) for d in raw.get("carteiras", [])]
            self.universes = [
                Universe.from_dict(d)
                for d in raw.get("universos", [])
                if not str(d.get("id", "")).startswith(PREDEFINED_PREFIX)
            ]
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            self.error = f"não foi possível ler {self.path}: {exc}"

    def save(self) -> None:
        if self.path is None:
            return
        if self.error:  # não sobrescreve um arquivo que não conseguimos ler
            raise OSError(self.error)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "versao": VERSION,
            "universos": [u.to_dict() for u in self.universes],
            "carteiras": [p.to_dict() for p in self.items],
        }
        fd, tmp = tempfile.mkstemp(prefix=".carteiras-", suffix=".json", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, pid: str) -> SavedPortfolio | None:
        return next((p for p in self.items if p.id == pid), None)

    def put(self, portfolio: SavedPortfolio) -> None:
        """Insere ou substitui (pelo id) e grava."""
        portfolio.updated = _now()
        for i, p in enumerate(self.items):
            if p.id == portfolio.id:
                self.items[i] = portfolio
                break
        else:
            self.items.append(portfolio)
        self.save()

    def remove(self, pid: str) -> None:
        self.items = [p for p in self.items if p.id != pid]
        self.save()

    def unique_name(self, base: str) -> str:
        names = {p.name for p in self.items}
        if base not in names:
            return base
        n = 2
        while f"{base} ({n})" in names:
            n += 1
        return f"{base} ({n})"

    def fund_ids(self) -> set[str]:
        """CNPJs (da classe) dos fundos que aparecem nas carteiras e nos universos do usuário: o
        robô de regulamentos lê esses primeiro."""
        keys = [h.key for p in self.items for h in p.holdings]
        for u in self.universes:
            keys += u.asset_keys() + [k for ks in u.subsets.values() for k in ks]
        return {k[3:].split("-")[0] for k in keys if k.startswith("FI:")}

    # universos ---------------------------------------------------------------------------------
    def all_universes(self) -> list[Universe]:
        return [*self.predefined, *self.universes]

    def universe(self, uid: str) -> Universe | None:
        return next((u for u in self.all_universes() if u.id == uid), None)

    def put_universe(self, universe: Universe) -> None:
        if universe.predefined:
            raise ValueError("universo predefinido não é editável: duplique-o")
        universe.updated = _now()
        for i, u in enumerate(self.universes):
            if u.id == universe.id:
                self.universes[i] = universe
                break
        else:
            self.universes.append(universe)
        self.save()

    def remove_universe(self, uid: str) -> None:
        """Apaga o universo; as carteiras dele continuam, como "sem universo"."""
        if uid.startswith(PREDEFINED_PREFIX):
            raise ValueError("universo predefinido não pode ser apagado")
        self.universes = [u for u in self.universes if u.id != uid]
        for p in self.items:
            if p.universe_id == uid:
                p.universe_id = ""
        self.save()

    def portfolios_of(self, uid: str) -> list[SavedPortfolio]:
        known = {u.id for u in self.all_universes()}
        if uid == "":
            return [p for p in self.items if p.universe_id not in known]
        return [p for p in self.items if p.universe_id == uid]

    def duplicate_universe(self, uid: str, name: str | None = None) -> Universe:
        """Cópia comum (editável) com os ativos atuais; de um predefinido, a regra vira texto."""
        u = self.universe(uid)
        if u is None:
            raise KeyError(uid)
        notes = u.notes
        if u.predefined:
            notes = f"Cópia de “{u.name}” em {_now()[:10]} (lista fixa, não recalculada). {u.notes}"
        copy = Universe(
            name or self.unique_universe_name(f"{u.name} (cópia)"),
            [Holding(h.key, 0.0, h.label, h.group) for h in u.assets],
            {k: list(v) for k, v in u.subsets.items()},
            notes,
        )
        self.put_universe(copy)
        return copy

    def unique_universe_name(self, base: str) -> str:
        names = {u.name for u in self.all_universes()}
        if base not in names:
            return base
        n = 2
        while f"{base} ({n})" in names:
            n += 1
        return f"{base} ({n})"
