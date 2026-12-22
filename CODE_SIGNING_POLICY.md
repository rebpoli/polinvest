# Política de assinatura de código

Os executáveis do Polinvest para Windows (`Polinvest.exe`, `polinvest-cli.exe` e o instalador
`Polinvest-…-windows-setup.exe`) publicados em
[Releases](https://github.com/rebpoli/polinvest/releases) são assinados digitalmente.

**Assinatura de código gratuita fornecida por [SignPath.io](https://about.signpath.io/), com
certificado emitido pela [SignPath Foundation](https://signpath.org/).**

## O que é assinado

- Só o que é gerado pelo GitHub Actions a partir deste repositório público, pelo workflow
  [`release.yml`](.github/workflows/release.yml), em máquinas do próprio GitHub, a partir de uma
  tag de versão (`v…`).
- Nenhum binário montado fora do GitHub Actions é assinado. Todo o código é do projeto ou de
  bibliotecas de código aberto (lista em [`pyproject.toml`](pyproject.toml)); não há componentes
  proprietários.

## Papéis

| Papel | Quem |
|---|---|
| Autores (podem enviar código ao repositório) | [rebpoli](https://github.com/rebpoli) |
| Revisores (revisam contribuições externas antes do merge) | [rebpoli](https://github.com/rebpoli) |
| Aprovadores (aprovam cada pedido de assinatura no SignPath) | [rebpoli](https://github.com/rebpoli) |

Contribuições de fora entram só por pull request, revisado antes do merge. Quem tem papel no
projeto usa autenticação de dois fatores no GitHub e no SignPath.

## Como conferir

No Windows: botão direito no `.exe` → *Propriedades* → *Assinaturas digitais*. O signatário é
**SignPath Foundation**. Se um executável do Polinvest não tiver assinatura válida, não o use e
avise em [Issues](https://github.com/rebpoli/polinvest/issues).

## Privacidade

Ver [PRIVACY.md](PRIVACY.md): o app não coleta nem envia dados do usuário.
