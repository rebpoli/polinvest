"""Universos e carteiras salvos pelo usuário (sessão Carteiras).

Fluxo: (1) o usuário define **universos** (conjuntos nomeados de ativos de interesse, com
subconjuntos opcionais); (2) monta carteiras à mão a partir de um universo; (3) o otimizador
procura as melhores carteiras no universo inteiro ou (4) num subconjunto escolhido; as aprovadas
voltam como carteiras do universo.

Ficam num arquivo JSON legível (``carteiras.json`` na pasta de dados), fora da base DuckDB: dá
para copiar, versionar ou editar à mão, e salvar não depende da base estar livre. A gravação é
atômica (arquivo temporário + troca), para um travamento não corromper a lista.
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

    def asset_keys(self) -> list[str]:
        return [a.key for a in self.assets]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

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


class PortfolioLibrary:
    """Lista de carteiras salvas, com persistência em JSON."""

    def __init__(self, path: Path | None) -> None:
        self.path = path  # None = só em memória (testes)
        self.items: list[SavedPortfolio] = []
        self.universes: list[Universe] = []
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
            self.universes = [Universe.from_dict(d) for d in raw.get("universos", [])]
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

    # universos ---------------------------------------------------------------------------------
    def universe(self, uid: str) -> Universe | None:
        return next((u for u in self.universes if u.id == uid), None)

    def put_universe(self, universe: Universe) -> None:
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
        self.universes = [u for u in self.universes if u.id != uid]
        for p in self.items:
            if p.universe_id == uid:
                p.universe_id = ""
        self.save()

    def portfolios_of(self, uid: str) -> list[SavedPortfolio]:
        known = {u.id for u in self.universes}
        if uid == "":
            return [p for p in self.items if p.universe_id not in known]
        return [p for p in self.items if p.universe_id == uid]

    def unique_universe_name(self, base: str) -> str:
        names = {u.name for u in self.universes}
        if base not in names:
            return base
        n = 2
        while f"{base} ({n})" in names:
            n += 1
        return f"{base} ({n})"
