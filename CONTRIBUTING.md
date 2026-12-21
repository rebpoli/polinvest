# Como contribuir

Obrigado pelo interesse! Antes de tudo, leia a
[política de conflito de interesses](docs/politica-conflito-de-interesses.md): ela é condição para contribuir.

## Ambiente (Linux / WSL2)
```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
sudo apt install -y libxcb-cursor0   # recomendado para a GUI (Qt 6 / X11)
```

## Verificações (as mesmas do CI)
```bash
.venv/bin/ruff check src tests
.venv/bin/ruff format --check src tests
.venv/bin/mypy
.venv/bin/pytest                 # offline (GUI roda sem tela)
.venv/bin/pytest -m network      # opcional: consulta as APIs reais
```

## Regras do projeto
- **A GUI não contém lógica financeira**: tudo o que ela mostra vem do núcleo e é testável sem ela.
- **Nenhum número sem procedência**: período, fonte e versão dos dados.
- **Parsers de dados externos** são funções puras testadas com respostas reais guardadas em `tests/fixtures/`.
- **Decisões de metodologia** viram ADR em `docs/adr/`, com referências.
- Textos da interface e documentação em **português**; código e identificadores em inglês.
- Mensagens de commit no formato `tipo: descrição` (`feat`, `fix`, `docs`, `test`, `refactor`, `chore`).
