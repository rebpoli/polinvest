"""Diretórios do app e preferências do usuário (arquivo JSON local)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

from platformdirs import user_config_path, user_data_path

APP_NAME = "polinvest"


def data_dir() -> Path:
    """Onde fica a base histórica local (F1). `POLINVEST_DATA_DIR` sobrescreve."""
    override = os.environ.get("POLINVEST_DATA_DIR")
    return Path(override) if override else user_data_path(APP_NAME, appauthor=False)


def config_dir() -> Path:
    return user_config_path(APP_NAME, appauthor=False)


@dataclass
class Settings:
    currency: str = "BRL"  # moeda de exibição: BRL | USD
    real_terms: bool = False  # False = nominal, True = descontada a inflação
    enable_yahoo: bool = False  # provedor opcional (D-10), desligado por padrão
    refresh_seconds: int = 60
    panel_keys: list[str] = field(default_factory=list)  # vazio = lista padrão
    show_market: bool = True  # painel "Mercado hoje"
    market_favorites: list[str] | None = None  # None = favoritos padrão; [] = nenhum
    market_only_favorites: bool = False  # Mercado hoje mostra só os favoritos
    show_info: bool = True  # painel "Sobre"
    show_tips: bool = True  # dicas em pop-up ao passar o mouse
    auto_update: bool = True  # atualiza a base diária em segundo plano ao abrir o app
    last_auto_update: str = ""  # ISO 8601 da última atualização automática
    initial_load_pending: bool = False  # carga inicial começou e não terminou: retoma ao abrir
    advanced: bool = False  # modo avançado: mostra séries técnicas (ex.: prazo constante _CM)
    session: str = "chart"  # sessão aberta por último
    chart_presets: list[dict[str, object]] = field(default_factory=list)
    view_state: dict[str, object] = field(
        default_factory=dict
    )  # tela como foi deixada (reabre igual)

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        path = path or config_dir() / "settings.json"
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in raw.items() if k in known})

    def save(self, path: Path | None = None) -> None:
        path = path or config_dir() / "settings.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2, ensure_ascii=False), encoding="utf-8")
