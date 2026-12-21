"""Explicações de cada ticker/série (o que é, como ler, cuidados) e números rápidos da base local.

Textos descritivos e neutros: explicam o instrumento, não recomendam compra ou venda
(docs/politica-conflito-de-interesses.md).
"""

from __future__ import annotations

import html
import math
from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class Text:
    what: str
    read: str = ""
    caution: str = ""


_IMA = "Índice da ANBIMA calculado com os preços de mercado dos títulos públicos; já inclui juros recebidos (retorno total, sem taxas nem impostos)."

TEXTS: dict[str, Text] = {
    # --- Brasil, bolsa ---
    "IBOV": Text(
        "Principal índice da bolsa brasileira: carteira teórica das ações mais negociadas da B3, "
        "revista a cada 4 meses. É um índice de retorno total (considera os proventos reinvestidos).",
        "Sobe e desce com as grandes empresas (bancos, Petrobras, Vale e outras). Para comparar "
        "com renda fixa, use a base 100 e o CDI no mesmo período.",
        "Antes de 1994 os valores refletem hiperinflação e 11 mudanças de escala (ajustadas aqui). "
        "Comparações longas devem ser feitas em termos reais.",
    ),
    "IFIX": Text(
        "Índice de fundos imobiliários (FIIs) negociados na B3, de retorno total (inclui rendimentos distribuídos).",
        "Reage a juros longos: costuma cair quando as taxas pré e reais sobem.",
        "Rendimentos de FIIs para pessoa física têm regras de isenção específicas e mutáveis.",
    ),
    "SMLL": Text(
        "Índice de empresas de menor capitalização da B3 (small caps).",
        "Mais volátil que o Ibovespa e mais sensível ao ciclo doméstico e aos juros.",
    ),
    "IDIV": Text(
        "Índice das ações com maior retorno em dividendos entre as mais negociadas da B3.",
        "Tende a ter setores defensivos (energia, bancos, saneamento).",
        "Dividendo alto no passado não garante dividendo futuro.",
    ),
    # --- juros e inflação ---
    "CDI": Text(
        "Taxa média dos empréstimos de um dia entre bancos. É a referência dos investimentos "
        "pós-fixados (CDB, fundos DI) e o 'custo de oportunidade' no Brasil.",
        "O índice acumulado mostra quanto R$ 100 aplicados a 100% do CDI teriam virado, antes de impostos.",
        "Anualizado em 252 dias úteis. Investimentos reais rendem um percentual do CDI e pagam IR.",
    ),
    "SELIC": Text(
        "Taxa básica de juros, definida pelo Copom em 8 reuniões por ano. A Selic efetiva fica "
        "muito perto do CDI.",
        "Juros altos encarecem crédito e favorecem a renda fixa; cortes tendem a ajudar ações e títulos longos.",
    ),
    "SELIC_META": Text("Meta da taxa Selic definida pelo Copom (% ao ano).", "Mudanças em degraus, a cada reunião."),
    "IPCA": Text(
        "Inflação oficial do Brasil (IBGE): variação de preços para famílias com renda de 1 a 40 salários mínimos.",
        "A meta de inflação é 3% ao ano (tolerância de 1,5 p.p.). Use para descontar retornos ('real').",
    ),
    "IPCA12": Text(
        "IPCA acumulado nos últimos 12 meses.",
        "Compare com a meta de 3% ao ano e com a Selic: a diferença é o juro real de curto prazo.",
    ),
    "IGPM": Text(
        "Índice Geral de Preços do Mercado (FGV): mistura preços ao produtor, ao consumidor e da construção.",
        "Usado em contratos de aluguel e tarifas; oscila mais que o IPCA por pesar commodities e câmbio.",
    ),
    "IPCA_6": Text(
        "Referência sintética: inflação (IPCA) mais 6% ao ano de juro real, composta mês a mês.",
        "Meta comum de longo prazo (previdência). Se uma carteira fica abaixo dela por muito tempo, "
        "rendeu menos que um título IPCA+ de 6%.",
        "É uma régua, não um investimento: títulos IPCA+ reais pagaram taxas diferentes ao longo do tempo.",
    ),
    "DI": Text(
        "Taxa pré do contrato de DI futuro (DI1) da B3: o juro médio que o mercado cobra hoje até o vencimento.",
        "É a principal 'curva de juros' do Brasil. Subida das taxas longas = mercado exige mais "
        "prêmio (risco fiscal, inflação esperada).",
        "Contrato futuro: preço cotado em taxa, com ajuste diário. Os vencimentos mais curtos são os mais líquidos.",
    ),
    "BR_PRE": Text(
        "Juro prefixado do governo brasileiro no prazo indicado. Histórico com a taxa de UM título "
        "real: o prefixado do Tesouro (LTN/NTN-F) com vencimento mais próximo do prazo, como o "
        "TVC:BR10Y. O painel mostra o DI futuro.",
        "Taxa efetivamente negociada; o prazo real oscila em torno do nominal. Para análises "
        "históricas suaves, prefira a versão _CM (prazo constante, interpolada). Compare com a "
        "inflação implícita para separar juro real e expectativa de inflação.",
        "Quando o título de referência troca, a série dá pequenos saltos.",
    ),
    "BR_PRE_CM": Text(
        "Juro prefixado estimado EXATAMENTE no prazo (prazo constante, 'constant maturity'): "
        "interpolação entre os dois títulos do Tesouro vizinhos do dia, um antes e um depois.",
        "Sem saltos de troca de título: melhor para comparar épocas, correlações e otimização. "
        "A versão sem _CM é a taxa de um título real (estilo TradingView); diferem por centésimos.",
        "Estimada, não negociada. Só existe quando há títulos dos dois lados do prazo (nunca extrapola).",
    ),
    "BR_REAL": Text(
        "Juro real (acima do IPCA) pago pelos títulos Tesouro IPCA+ no prazo indicado, interpolado.",
        "Taxas reais acima de 6% são historicamente altas no Brasil; refletem prêmio de risco.",
        "O preço de um título longo cai quando a taxa sobe: marcação a mercado antes do vencimento.",
    ),
    "BEI": Text(
        "Inflação implícita: (1 + juro pré) / (1 + juro real) − 1 no mesmo prazo.",
        "Se você espera inflação acima dela, títulos IPCA+ tendem a render mais que prefixados.",
        "Inclui prêmio de risco inflacionário: não é previsão pura de inflação.",
    ),
    # --- ANBIMA ---
    "IMAB": Text(f"Carteira de todos os títulos públicos atrelados ao IPCA (NTN-B). {_IMA}",
                 "Mede o desempenho de 'Tesouro IPCA+' de todos os prazos.",
                 "Oscila bastante com os juros reais longos (duration alta)."),
    "IMAB5": Text(f"NTN-B com vencimento em até 5 anos. {_IMA}", "Renda fixa IPCA+ de menor oscilação."),
    "IMAB5MAIS": Text(f"NTN-B com vencimento acima de 5 anos. {_IMA}",
                      "O mais sensível a juros reais: ganha muito quando caem e perde quando sobem."),
    "IMAS": Text(f"Títulos pós-fixados à Selic (LFT, o 'Tesouro Selic'). {_IMA}",
                 "Quase sem oscilação; rende perto do CDI."),
    "IMAGERAL": Text(f"Todos os títulos públicos federais em mercado. {_IMA}", "Retrato médio da dívida pública."),
    "IMAGERALEXC": Text(f"IMA-Geral sem os títulos atrelados ao IGP-M. {_IMA}"),
    "IRFM": Text(f"Títulos públicos prefixados (LTN e NTN-F). {_IMA}",
                 "Ganha quando os juros pré caem; perde quando sobem."),
    "IRFM1": Text(f"Prefixados com até 1 ano. {_IMA}", "Baixa oscilação; próximo do CDI."),
    "IRFM1MAIS": Text(f"Prefixados com mais de 1 ano. {_IMA}", "Mais sensível a mudanças nos juros pré."),
    "IDKAIPCA2A": Text("Carteira sintética de títulos IPCA+ com prazo constante de 2 anos (ANBIMA).",
                       "Juro real de prazo curto/médio, sem o efeito de títulos vencendo."),
    "IDKAPRE1A": Text("Carteira sintética prefixada com prazo constante de 1 ano (ANBIMA)."),
    "IHFA": Text("Índice de fundos multimercado da ANBIMA, líquido de taxas.",
                 "Mostra o resultado médio da indústria de multimercados; compare com o CDI.",
                 "Média de muitos fundos: o seu fundo pode ser bem diferente."),
    # --- ETFs B3 ---
    "BOVA11": Text("ETF que replica o Ibovespa.", "Forma simples e barata de ter o índice inteiro.",
                   "Diferenças pequenas para o índice por taxa de administração e caixa."),
    "SMAL11": Text("ETF que replica o índice de small caps (SMLL)."),
    "DIVO11": Text("ETF que replica o IDIV (ações de maiores dividendos).",
                   "Os dividendos recebidos pelo fundo são reinvestidos na cota."),
    "IVVB11": Text("ETF do S&P 500 negociado em reais, sem proteção cambial.",
                   "Rende S&P 500 + variação do dólar: forma de diversificar fora do Brasil na B3."),
    "B5P211": Text("ETF que replica o IMA-B 5 P2 (NTN-B de até 5 anos).",
                   "Renda fixa IPCA+ curta numa cota negociada em bolsa."),
    "IMAB11": Text("ETF que replica o IMA-B (NTN-B de todos os prazos).", "Oscila com os juros reais."),
    "IRFM11": Text("ETF que replica o IRF-M P2 (títulos prefixados).", "Ganha quando os juros pré caem."),
    "LFTB11": Text("ETF de títulos Tesouro Selic (LFT); o índice de referência mira um prazo médio de ~760 dias.",
                   "Comportamento próximo do CDI, em cota negociada em bolsa.",
                   "Confira o regulamento e o índice de referência na página do gestor."),
    "FIXA11": Text("ETF de renda fixa prefixada de prazo intermediário (~3 anos), negociado na B3.",
                   "Ganha quando os juros pré caem.", "Confira o índice de referência no regulamento."),
    "GOLD11": Text("ETF que acompanha o preço do ouro em reais.", "Inclui a variação do dólar."),
    "HASH11": Text("ETF de uma cesta de criptoativos (índice Nasdaq Crypto).", "",
                   "Volatilidade muito alta; quedas de mais de 70% já ocorreram."),
    # --- EUA ---
    "SPX": Text("Índice das 500 maiores empresas dos EUA (S&P 500), ponderado por valor de mercado.",
                "Referência mundial de ações. A série de preços não inclui dividendos (~1,5% a 2% ao ano)."),
    "NDX": Text("Índice da Nasdaq, concentrado em tecnologia.", "Mais volátil que o S&P 500."),
    "ES": Text("Contrato futuro do S&P 500 (CME), negociado quase 24 h.",
               "Antecipa a abertura do mercado americano.", "Série contínua mistura vencimentos (rolagens)."),
    "VIX": Text("Volatilidade implícita de 30 dias das opções do S&P 500 ('índice do medo').",
                "Abaixo de 15: calmaria; acima de 30: estresse. Não é um ativo para investir diretamente."),
    "DXY": Text("Valor do dólar contra 6 moedas (o euro pesa ~58%).",
                "Dólar forte no mundo costuma pressionar moedas emergentes, como o real."),
    "US3M": Text("Rendimento dos títulos do Tesouro americano de 3 meses (% a.a.).",
                 "Acompanha de perto os juros do Fed: é o 'CDI dos EUA'."),
    "US5Y": Text("Rendimento do Treasury de 5 anos (% a.a.)."),
    "US10Y": Text("Rendimento do Treasury de 10 anos (% a.a.): a taxa de juros mais importante do mundo.",
                  "Quando sobe, pressiona ações e moedas emergentes."),
    "US30Y": Text("Rendimento do Treasury de 30 anos (% a.a.)."),
    "VTI": Text("ETF da Vanguard com todo o mercado de ações dos EUA (~4.000 empresas).", "Taxa muito baixa."),
    "VXUS": Text("ETF da Vanguard com ações de todos os países fora dos EUA (desenvolvidos e emergentes)."),
    "VNQ": Text("ETF de REITs americanos (fundos imobiliários dos EUA)."),
    "BND": Text("ETF com todo o mercado de títulos americanos de grau de investimento."),
    "VGIT": Text("ETF de Treasuries de prazo intermediário (3 a 10 anos)."),
    "TLT": Text("ETF de Treasuries de mais de 20 anos.",
                "Muito sensível a juros: perdeu cerca de metade do valor entre 2020 e 2023."),
    "TIP": Text("ETF de Treasuries indexados à inflação americana (TIPS): o 'IPCA+' dos EUA."),
    "SGOV": Text("ETF de T-Bills de 0 a 3 meses: equivalente americano a um fundo DI.",
                 "Oscilação mínima; rende perto dos juros do Fed."),
    "GLD": Text("ETF lastreado em ouro físico."),
    # --- commodities ---
    "UKOIL": Text("Petróleo Brent (Mar do Norte), referência mundial e da Petrobras, em US$/barril.",
                  "", "Série contínua de futuros: mistura vencimentos."),
    "USOIL": Text("Petróleo WTI (EUA), em US$/barril.", "", "Série contínua de futuros: mistura vencimentos."),
    "TIO": Text("Minério de ferro 62% Fe entregue na China, em US$/tonelada (equivale ao TIO2! do TradingView).",
                "Muito relevante para a Vale e para as exportações brasileiras."),
    "GOLD": Text("Ouro, contrato futuro (US$/onça troy).", "Proteção histórica em crises e contra inflação."),
    "COPPER": Text("Cobre, contrato futuro (US$/libra).", "Termômetro do ciclo industrial global."),
    # --- moedas e cripto ---
    "USDBRL": Text("Reais por dólar. No histórico: PTAX, a taxa oficial do Banco Central.",
                   "Dólar subindo = real se desvalorizando: encarece importados e ativos no exterior "
                   "ficam mais valiosos em reais."),
    "PTAX_USD": Text("PTAX: média das cotações do dólar apuradas pelo Banco Central em 4 janelas do dia.",
                     "Taxa oficial usada em contratos e na conversão de investimentos no exterior.",
                     "Antes de 07/1994 está em moedas antigas (cruzeiro, cruzado…)."),
    "EURBRL": Text("Reais por euro."),
    "BTCUSD": Text("Bitcoin em dólares.", "", "Volatilidade muito alta; quedas de 70% a 80% já ocorreram várias vezes."),
    "BTCBRL": Text("Bitcoin em reais (inclui a variação do dólar).", "", "Volatilidade muito alta."),
    "CURVA": Text(
        "Curva de juros: a taxa prefixada para cada prazo, de meses a ~15 anos.",
        "Inclinada para cima: o mercado exige mais para prazos longos. Invertida (curtos acima "
        "dos longos): o mercado espera cortes de juros. Compare com curvas passadas para ver o deslocamento.",
    ),
}  # fmt: skip


def _text_for(key: str) -> Text | None:
    if key in TEXTS:
        return TEXTS[key]
    if key.startswith("DI1"):
        return TEXTS["DI"]
    if key.endswith("_REAL"):
        return TEXTS["BR_REAL"]
    if key.startswith("BEI"):
        return TEXTS["BEI"]
    if key.endswith("_CM"):
        return TEXTS["BR_PRE_CM"]
    if key.startswith("BR") and key.endswith("Y"):
        return TEXTS["BR_PRE"]
    return None


@dataclass(frozen=True)
class Stats:
    last: float
    last_date: pd.Timestamp
    first_date: pd.Timestamp
    is_rate: bool
    ret: dict[str, float]  # "1 ano" → %
    cagr: float
    vol: float  # % a.a.
    max_dd: float  # %
    rate_range: tuple[float, float, float] | None = None  # mín, média 5a, máx


def compute_stats(s: pd.Series, *, is_rate: bool) -> Stats | None:
    s = s.dropna()
    if len(s) < 2:
        return None
    last_date = s.index[-1]
    if is_rate:
        five = s[s.index >= last_date - pd.Timedelta(days=5 * 365)]
        return Stats(float(s.iloc[-1]), last_date, s.index[0], True, {}, math.nan, math.nan, math.nan,
                     (float(s.min()), float(five.mean()), float(s.max())))  # fmt: skip
    ret = {}
    for label, years in (("1 ano", 1), ("5 anos", 5), ("10 anos", 10)):
        past = s[s.index <= last_date - pd.Timedelta(days=int(years * 365.25))]
        if not past.empty and past.iloc[-1] > 0:
            ret[label] = (s.iloc[-1] / past.iloc[-1] - 1) * 100
    years_total = (last_date - s.index[0]).days / 365.25
    cagr = (
        ((s.iloc[-1] / s.iloc[0]) ** (1 / years_total) - 1) * 100
        if years_total > 0 and s.iloc[0] > 0
        else math.nan
    )
    recent = s[s.index >= last_date - pd.Timedelta(days=5 * 365)]
    logret = np.log(recent / recent.shift(1)).dropna()
    per_year = (
        len(logret) / max((recent.index[-1] - recent.index[0]).days / 365.25, 1e-9)
        if len(logret)
        else 0
    )
    vol = float(logret.std() * math.sqrt(per_year) * 100) if len(logret) > 10 else math.nan
    max_dd = float((s / s.cummax() - 1).min() * 100)
    return Stats(float(s.iloc[-1]), last_date, s.index[0], False, ret, float(cagr), vol, max_dd)


def _n(v: float, d: int = 2) -> str:
    from polinvest import fmt

    return "—" if v is None or (isinstance(v, float) and math.isnan(v)) else fmt.num(v, d)


def render(key: str, title: str, *, meta: list[tuple[str, str]] | None = None, stats: Stats | None = None,
           extra: str = "") -> str:  # fmt: skip
    """HTML do painel de descrição."""
    from polinvest import fmt

    t = _text_for(key)
    e = html.escape
    parts = [f"<h2 style='margin:0'>{e(title)}</h2><div style='color:#8b949e'>{e(key)}</div>"]
    if t:
        parts.append(f"<h4>O que é</h4><p>{e(t.what)}</p>")
        if t.read:
            parts.append(f"<h4>Como ler</h4><p>{e(t.read)}</p>")
        if t.caution:
            parts.append(f"<h4>Atenção</h4><p style='color:#d29922'>{e(t.caution)}</p>")
    elif extra:
        parts.append(f"<p>{e(extra)}</p>")
    if stats:
        rows = [("Último", f"{_n(stats.last, 2)}{' %' if stats.is_rate else ''} em {stats.last_date:%d/%m/%Y}"),
                ("Números calculados desde", f"{stats.first_date:%d/%m/%Y}")]  # fmt: skip
        if stats.rate_range:
            lo, avg5, hi = stats.rate_range
            rows += [
                ("Mínimo / máximo", f"{_n(lo)} % / {_n(hi)} %"),
                ("Média 5 anos", f"{_n(avg5)} %"),
            ]
        else:
            rows += [(f"Variação {k}", fmt.signed_pct(v)) for k, v in stats.ret.items()]
            rows += [
                ("Crescimento anual (todo o histórico)", f"{_n(stats.cagr)} % a.a."),
                ("Volatilidade (5 anos)", f"{_n(stats.vol, 1)} % a.a."),
                ("Pior queda desde o pico", f"{_n(stats.max_dd, 1)} %"),
            ]
        table = "".join(
            f"<tr><td style='color:#8b949e;padding-right:12px'>{e(a)}</td><td>{e(b)}</td></tr>"
            for a, b in rows
        )
        parts.append(f"<h4>Números (base local)</h4><table>{table}</table>")
        parts.append(
            "<p style='color:#8b949e'>Números passados não garantem resultados futuros.</p>"
        )
    if meta:
        table = "".join(
            f"<tr><td style='color:#8b949e;padding-right:12px'>{e(a)}</td><td>{e(b)}</td></tr>"
            for a, b in meta
            if b
        )
        parts.append(f"<h4>Dados</h4><table>{table}</table>")
    if extra and t:
        parts.append(f"<p style='color:#8b949e'>{e(extra)}</p>")
    return "".join(parts)
