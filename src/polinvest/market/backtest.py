"""Motor de simulação histórica de carteiras (RF-6): backtest, estratégias de aporte, janelas
móveis e crises. Puro numpy/pandas, sem banco: recebe uma matriz de retornos já alinhada.

CONTRATO DO MVP (docs/06-mvp.md). Implementação: agente "backtest".

Convenções (transparência — valem para todo resultado deste módulo)
-------------------------------------------------------------------
**Entrada.** ``returns`` tem uma linha por período (índice = data de FIM do período) e uma coluna
por ativo, com retornos SIMPLES do período (0,01 = 1%). Sem lacunas nos ativos usados.

**Datas do resultado.** O resultado tem n + 1 datas d₀, d₁, …, dₙ: d₀ é o "período 0" (a data
imediatamente anterior ao primeiro retorno — o fim do período anterior, inferido pela
periodicidade), e dₖ (k ≥ 1) é o fim do período k. ``wealth[dₖ]`` é o patrimônio em dₖ
DEPOIS do fluxo e do rebalanceamento daquela data.

**Timing dos fluxos.** Todo aporte/resgate acontece numa data dₖ e passa a render a partir do
período k + 1 — ou seja, o fluxo entra no INÍCIO do período, antes do retorno (o fim do período
anterior e o início do seguinte são o mesmo instante). O aporte inicial é o fluxo de d₀. Fluxos
agendados (recorrentes, parcelas, retiradas) acontecem nas datas d₀ … dₙ₋₁; a última data, dₙ,
serve só para medir o patrimônio final. No fluxo personalizado, cada data é levada à última
data do resultado que não seja posterior a ela (o início do período que a contém).

Em cada data dₖ, na ordem: (1) os ativos rendem o retorno do período k (os pesos derivam);
(2) entra o fluxo — aportes divididos pelos pesos-alvo (ou, em "rebalance_via_contribution",
para os ativos abaixo do alvo), resgates tirados proporcionalmente de todos os ativos;
(3) rebalanceamento, se a regra disparar (nunca em d₀ nem em dₙ).

**Custos.** ``cost`` × valor negociado, cobrado nos aportes, nos resgates e nos
rebalanceamentos (giro = Σ|compra/venda|), descontado proporcionalmente do patrimônio.
Antes do IR e sem come-cotas, taxas de administração além das embutidas nas séries, nem
spread de câmbio.

**TWR × TIR.** O retorno ponderado pelo tempo (TWR) de cada período é
``(wealth[k] − flows[k]) / wealth[k−1] − 1``: mede a carteira, independente de quanto e quando
se aportou. A TIR (retorno ponderado pelo dinheiro, ``xirr``) usa os fluxos datados e o saldo
final: mede a experiência do investidor, e depende do timing dos aportes. CAGR só tem sentido
sem fluxos intermediários (patrimônio final ÷ inicial); com fluxos, é reportado igual ao TWR.

**Drawdown.** ``max_dd`` e a série ``drawdown`` vêm do índice de TWR (cota), não do patrimônio,
para que um aporte não pareça ganho nem um resgate pareça perda; são números NEGATIVOS
(−0,35 = queda de 35% do pico ao vale). ``max_dd_money`` é a maior queda em dinheiro do ganho
acumulado (patrimônio − aportes líquidos), também negativa. ``recovery_periods`` conta os
períodos do vale do ``max_dd`` até a cota voltar ao pico anterior (NaN se não voltou).

**Métricas.** Frações decimais (0,05 = 5%); anualizadas com ``periods_per_year`` (12 no painel
mensal, 252 no diário). Volatilidade = desvio-padrão amostral dos retornos TWR × √períodos.
Sharpe = (TWR a.a. − caixa a.a.) / vol, com o caixa (CDI/T-bill) do mesmo período; sem série de
caixa, contra 0. Janelas de 12 meses = ``periods_per_year`` períodos consecutivos de TWR.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import numpy.typing as npt
import pandas as pd

from polinvest import fmt

RebalanceKind = Literal["none", "periodic", "band"]
ContributionKind = Literal[
    "lump",  # aporte único no início
    "recurring",  # valor fixo a cada `every` períodos (sem aporte inicial)
    "recurring_indexed",  # recorrente reajustado pela inflação do painel (ou growth_pa)
    "lump_recurring",  # inicial + recorrente
    "dca",  # valor único dividido em `parcels` aportes iguais
    "flow",  # lista de (data, valor): + aporte, − resgate
    "value_averaging",  # aporte variável para seguir a trajetória-alvo (target_growth_pa)
    "rebalance_via_contribution",  # recorrente que vai para os ativos abaixo do alvo
    "withdrawal_fixed_real",  # inicial e retiradas fixas corrigidas pela inflação
    "withdrawal_pct",  # inicial e retirada de % do saldo por ano
]

Arr = npt.NDArray[np.float64]
_EPS = 1e-9


@dataclass(frozen=True)
class Rebalance:
    kind: RebalanceKind = "periodic"
    every: int = 12  # períodos (meses no painel mensal)
    band: float = 0.05  # desvio absoluto do peso-alvo que dispara (kind="band")


@dataclass(frozen=True)
class Contribution:
    """Estratégia de aporte. Datas e timing: ver o topo do módulo.

    - ``lump``: ``initial`` em d₀.
    - ``recurring``: ``amount`` em d₀, d_every, d_2·every… (sem aporte inicial).
    - ``recurring_indexed``: como ``recurring``, com ``amount`` reajustado pela inflação
      acumulada desde d₀ (série ``inflation``) ou por ``growth_pa`` se dado.
    - ``lump_recurring``: ``initial`` em d₀ e ``amount`` em d_every, d_2·every…
    - ``dca``: ``initial`` dividido em ``parcels`` aportes iguais, em d₀, d_every…; o que ainda
      não foi aplicado fica FORA da carteira (não rende) — compare pela TIR.
    - ``flow``: ``initial`` em d₀ mais a lista ``flow`` de (data, valor).
    - ``value_averaging`` (Edleson, 1991): meta Vₖ = initial·(1+g)^(k/ppy) +
      amount·Σⱼ₌₁..ₖ (1+g)^((k−j)/ppy), g = ``target_growth_pa``; em cada data de aporte
      (d₀, d_every…) o fluxo é Vₖ − patrimônio, podendo ser negativo (resgate).
    - ``rebalance_via_contribution``: ``initial`` em d₀ e ``amount`` em d_every…, que vai para
      os ativos abaixo do peso-alvo, sem nunca vender (o rebalanceamento por venda é desligado).
    - ``withdrawal_fixed_real``: ``initial`` em d₀ e retirada de ``amount`` corrigido pela
      inflação (ou ``growth_pa``) em d_every, d_2·every…; se o saldo não cobre, retira o que
      há, o patrimônio zera e a simulação para de retirar (``metrics["depleted"] = 1``).
    - ``withdrawal_pct``: ``initial`` em d₀ e retirada de ``withdrawal_pct_pa`` × every/ppy do
      saldo em d_every, d_2·every…
    """

    kind: ContributionKind = "lump"
    initial: float = 10_000.0
    amount: float = 0.0  # valor recorrente (ou da retirada)
    every: int = 1  # períodos entre aportes
    parcels: int = 12  # dca
    growth_pa: float | None = None  # reajuste anual explícito (None = inflação do painel)
    target_growth_pa: float = 0.10  # value averaging
    withdrawal_pct_pa: float = 0.04
    flow: tuple[tuple[pd.Timestamp, float], ...] = ()


@dataclass
class Result:
    wealth: pd.Series  # patrimônio ao fim de cada período (moeda do painel)
    invested: pd.Series  # aportes líquidos acumulados (aportes − resgates)
    drawdown: pd.Series  # 0 a −1, do pico ao período
    weights: pd.DataFrame  # pesos efetivos ao fim de cada período
    flows: pd.Series  # fluxo de cada período (+ aporte, − resgate)
    metrics: dict[str, float] = field(default_factory=dict)
    # chaves obrigatórias de metrics: final, invested, gain, twr_pa, irr_pa, cagr, vol_pa,
    # sharpe (contra o `cash`), max_dd, max_dd_money, recovery_periods (nan se não recuperou),
    # worst_12m, best_12m, pct_positive_12m, years
    # chaves extras: contributed (aportes brutos), withdrawn (resgates brutos, positivo),
    # costs (custos pagos), depleted (1/0), cash_pa
    twr: pd.Series = field(default_factory=lambda: pd.Series(dtype=float))  # retornos TWR (d₁…dₙ)
    assumptions: list[str] = field(default_factory=list)  # premissas e avisos, em texto


@dataclass(frozen=True)
class Crisis:
    key: str
    name: str
    start: pd.Timestamp
    end: pd.Timestamp  # fim da queda; a recuperação é medida depois
    description: str


def _pct(x: float) -> str:
    """0,0123 → "1,23%" (vírgula decimal)."""
    return f"{fmt.num(x * 100, 2)}%"


def _ts(s: str) -> pd.Timestamp:
    return pd.Timestamp(s)


# Datas aproximadas de pico → vale, em meses inteiros (o painel padrão é mensal).
CRISES: list[Crisis] = [
    Crisis(
        "russia_1998",
        "Rússia/LTCM e desvalorização do real (1998–99)",
        _ts("1998-07-01"),
        _ts("1999-01-31"),
        "Moratória russa (ago/1998) e quebra do fundo LTCM; fuga de capital dos emergentes e fim "
        "da banda cambial no Brasil em jan/1999 (real de ~R$ 1,21 para ~R$ 2,0 por dólar). "
        "Fontes: BCB (PTAX), Fed (relatórios sobre o LTCM).",
    ),
    Crisis(
        "dotcom",
        "Bolha da internet (2000–02)",
        _ts("2000-04-01"),
        _ts("2002-09-30"),
        "Estouro da bolha de tecnologia: Nasdaq caiu ~78% (pico em 10/03/2000, vale em out/2002) "
        "e o S&P 500 ~49% até 09/10/2002; recessão nos EUA em 2001 e 11 de setembro. "
        "Fontes: Nasdaq, S&P Dow Jones Indices, NBER.",
    ),
    Crisis(
        "br_2002",
        "Eleição e câmbio no Brasil (2002)",
        _ts("2002-04-01"),
        _ts("2002-10-31"),
        "Incerteza eleitoral: dólar de ~R$ 2,30 para quase R$ 4,00 (PTAX máxima em 22/10/2002), "
        "risco-país (EMBI+ Brasil) acima de 2.000 pontos e Ibovespa em forte queda; acordo com o "
        "FMI em ago/2002. Fontes: BCB (PTAX), JP Morgan (EMBI+), B3.",
    ),
    Crisis(
        "gfc_2008",
        "Crise financeira global (2008–09)",
        _ts("2007-11-01"),
        _ts("2009-02-28"),
        "Crise do subprime e quebra do Lehman Brothers (15/09/2008): S&P 500 caiu ~57% (pico em "
        "09/10/2007, vale em 09/03/2009); Ibovespa ~60% (pico em mai/2008, vale em out/2008) e "
        "dólar de ~R$ 1,56 para ~R$ 2,50. Fontes: S&P Dow Jones Indices, B3, BCB (PTAX), NBER.",
    ),
    Crisis(
        "euro_2011",
        "Dívida europeia e rebaixamento dos EUA (2011)",
        _ts("2011-05-01"),
        _ts("2011-09-30"),
        "Crise das dívidas soberanas na zona do euro e rebaixamento da nota dos EUA pela S&P "
        "(05/08/2011): S&P 500 caiu ~19% e as bolsas emergentes mais. "
        "Fontes: S&P Global Ratings, BCE.",
    ),
    Crisis(
        "br_2015",
        "Recessão brasileira (2014–16)",
        _ts("2014-09-01"),
        _ts("2016-01-31"),
        "Recessão de 2014–16 (datação do CODACE/FGV: 2º tri/2014 a 4º tri/2016), perda do grau "
        "de investimento (S&P, set/2015), dólar acima de R$ 4,00 e Ibovespa no vale em jan/2016. "
        "Fontes: CODACE/FGV IBRE, IBGE, BCB, B3.",
    ),
    Crisis(
        "joesley_2017",
        "Áudios da JBS / \u201cJoesley Day\u201d (2017)",
        _ts("2017-05-01"),
        _ts("2017-06-30"),
        "Divulgação dos áudios do empresário Joesley Batista (17/05/2017): no dia seguinte o "
        "Ibovespa caiu ~8,8% com circuit breaker e o dólar subiu ~8%. Fontes: B3, BCB (PTAX).",
    ),
    Crisis(
        "truckers_2018",
        "Greve dos caminhoneiros (2018)",
        _ts("2018-03-01"),
        _ts("2018-06-30"),
        "Greve dos caminhoneiros (mai/2018) somada à alta dos juros nos EUA: Ibovespa caiu ~20% "
        "do pico de fevereiro e o dólar passou de R$ 3,90. Fontes: B3, BCB (PTAX).",
    ),
    Crisis(
        "covid_2020",
        "Covid-19 (2020)",
        _ts("2020-02-01"),
        _ts("2020-03-31"),
        "Pandemia de Covid-19: S&P 500 caiu ~34% de 19/02 a 23/03/2020; Ibovespa ~45% com seis "
        "circuit breakers em março; dólar acima de R$ 5,00. Fontes: S&P Dow Jones Indices, B3, "
        "BCB (PTAX).",
    ),
    Crisis(
        "br_rates_2021",
        "Alta de juros no Brasil (2021)",
        _ts("2021-01-01"),
        _ts("2021-12-31"),
        "Selic de 2% para 9,25% ao longo de 2021 com inflação acima de 10%: títulos prefixados e "
        "atrelados à inflação perderam (IRF-M e IMA-B negativos no ano) e o Ibovespa caiu ~12%. "
        "Fontes: BCB (Copom), ANBIMA, B3.",
    ),
    Crisis(
        "rates_2022",
        "Inflação e juros globais (2022)",
        _ts("2022-01-01"),
        _ts("2022-10-31"),
        "Fed sobe os juros de ~0% para mais de 4% no ano: pior ano dos títulos americanos em "
        "décadas (índice agregado de renda fixa dos EUA ~−13%), S&P 500 ~−25% no vale e Nasdaq "
        "~−35%; no Brasil a Selic chega a 13,75% (ago/2022). Fontes: Fed, Bloomberg (índice "
        "agregado), S&P Dow Jones Indices, BCB.",
    ),
    Crisis(
        "br_fiscal_2024",
        "Estresse fiscal no Brasil (2024)",
        _ts("2024-10-01"),
        _ts("2024-12-31"),
        "Desconfiança com o pacote fiscal: dólar acima de R$ 6,00 pela primeira vez (dez/2024), "
        "juros futuros longos acima de 15% e Ibovespa em queda; leilões de câmbio do BCB. "
        "Fontes: BCB (PTAX), B3.",
    ),
]


# --- datas ------------------------------------------------------------------------------------
def _start_date(index: pd.DatetimeIndex, periods_per_year: int) -> pd.Timestamp:
    """Data d₀: o fim do período anterior ao primeiro retorno."""
    first = pd.Timestamp(index[0])
    if periods_per_year == 252:
        return pd.Timestamp(first - pd.offsets.BDay(1))
    if 12 % periods_per_year == 0:
        months = 12 // periods_per_year
        if first.is_month_end:
            return pd.Timestamp(first - pd.offsets.MonthEnd(months))
        return pd.Timestamp(first - pd.DateOffset(months=months))
    if len(index) > 1:
        return pd.Timestamp(first - (index[1] - index[0]))
    return pd.Timestamp(first - pd.Timedelta(days=365.25 / periods_per_year))


def _year_fractions(dates: pd.DatetimeIndex) -> Arr:
    """Anos desde a primeira data (convenção do XIRR do Excel: dias / 365)."""
    days = (dates - dates[0]).days.to_numpy(dtype=np.float64)
    return np.asarray(days / 365.0, dtype=np.float64)


# --- TIR --------------------------------------------------------------------------------------
def _xirr_core(t: Arr, c: Arr) -> float:
    """TIR anual dos fluxos ``c`` nos instantes ``t`` (anos). Raiz de Σ cᵢ·(1+r)^(−tᵢ) = 0,
    procurada na variável x = ln(1+r): varredura por mudança de sinal, bisseção e Newton."""
    mask = np.abs(c) > 1e-12
    t, c = t[mask], c[mask]
    if t.size < 2 or not (np.any(c > 0) and np.any(c < 0)):
        return math.nan
    tmax = float(np.max(np.abs(t))) or 1.0
    lim = min(9.0, 700.0 / tmax)  # evita estouro em exp(t·x)
    xs = np.linspace(-lim, min(7.0, 700.0 / tmax), 321)
    with np.errstate(over="ignore", invalid="ignore"):
        vals = (c[None, :] * np.exp(-np.outer(xs, t))).sum(axis=1)
    finite = np.isfinite(vals)
    sign = np.sign(vals)
    cands = [
        i
        for i in range(len(xs) - 1)
        if finite[i] and finite[i + 1] and sign[i] != 0 and sign[i] != sign[i + 1]
    ]
    exact = [i for i in range(len(xs)) if finite[i] and vals[i] == 0.0]
    if exact:
        return float(np.expm1(xs[exact[0]]))
    if not cands:
        return math.nan
    # várias raízes (fluxos que trocam de sinal muitas vezes): a mais próxima de r = 0
    i = min(cands, key=lambda j: abs(xs[j]))
    lo, hi = float(xs[i]), float(xs[i + 1])
    flo = float(vals[i])

    def f(x: float) -> float:
        return float(np.sum(c * np.exp(-t * x)))

    for _ in range(200):  # bisseção até um intervalo estreito
        mid = 0.5 * (lo + hi)
        fm = f(mid)
        if fm == 0.0:
            return float(np.expm1(mid))
        if (fm > 0) == (flo > 0):
            lo, flo = mid, fm
        else:
            hi = mid
        if hi - lo < 1e-10:
            break
    x = 0.5 * (lo + hi)
    for _ in range(20):  # Newton para polir, sem sair do intervalo
        e = np.exp(-t * x)
        fx = float(np.sum(c * e))
        d = float(-np.sum(c * t * e))
        if d == 0.0:
            break
        nx = x - fx / d
        if not (lo <= nx <= hi):
            break
        if abs(nx - x) < 1e-15:
            x = nx
            break
        x = nx
    return float(np.expm1(x))


def xirr(dates: pd.DatetimeIndex, flows: list[float]) -> float:
    """TIR anual de fluxos datados (convenção do investidor: aporte negativo, saldo final positivo)."""
    if len(dates) != len(flows):
        raise ValueError("datas e fluxos com tamanhos diferentes")
    if len(dates) == 0:
        return math.nan
    idx = pd.DatetimeIndex(dates)
    order = np.argsort(idx.asi8, kind="stable")
    idx = idx[order]
    c = np.asarray(flows, dtype=np.float64)[order]
    return _xirr_core(_year_fractions(idx), c)


# --- aportes mensais num único ativo (gráfico) -------------------------------------------------
@dataclass(frozen=True)
class MonthlyContributions:
    """Aporte fixo no 1º pregão de cada mês, comprado ao preço daquele dia.

    ``balance`` e ``invested`` são diários (mesmo índice dos preços, a partir de ``start``);
    ``irr_pa`` é a TIR anual dos aportes contra o saldo da última data."""

    balance: pd.Series
    invested: pd.Series
    contribution_dates: pd.DatetimeIndex
    irr_pa: float

    @property
    def final(self) -> float:
        return float(self.balance.iloc[-1]) if len(self.balance) else math.nan

    @property
    def total_invested(self) -> float:
        return float(self.invested.iloc[-1]) if len(self.invested) else 0.0

    @property
    def gain(self) -> float:
        return self.final - self.total_invested


def monthly_contributions(
    prices: pd.Series, amount: float, start: pd.Timestamp | None = None
) -> MonthlyContributions:
    """Saldo de quem aporta ``amount`` todo mês (1º pregão do mês, a partir de ``start``) num
    ativo cujo preço (ou índice de retorno total) é ``prices``. Sem custos nem impostos."""
    s = prices.dropna().astype(float)
    s = s[s > 0].sort_index()
    if start is not None:
        s = s[s.index >= start]
    if s.empty:
        empty = pd.Series(dtype=float)
        return MonthlyContributions(empty, empty, pd.DatetimeIndex([]), math.nan)
    idx = pd.DatetimeIndex(s.index)
    first_of_month = ~idx.to_period("M").duplicated()
    paid = np.where(first_of_month, float(amount), 0.0)
    units = np.cumsum(paid / s.to_numpy())
    balance = pd.Series(units * s.to_numpy(), index=idx)
    invested = pd.Series(np.cumsum(paid), index=idx)
    when = idx[first_of_month]
    flows = [-float(amount)] * len(when) + [float(balance.iloc[-1])]
    irr = xirr(when.append(pd.DatetimeIndex([idx[-1]])), flows)
    return MonthlyContributions(balance, invested, when, irr)


# --- métricas ---------------------------------------------------------------------------------
_METRIC_KEYS = (
    "final",
    "invested",
    "gain",
    "twr_pa",
    "irr_pa",
    "cagr",
    "vol_pa",
    "sharpe",
    "max_dd",
    "max_dd_money",
    "recovery_periods",
    "worst_12m",
    "best_12m",
    "pct_positive_12m",
    "years",
)


def _twr_returns(w: Arr, f: Arr) -> Arr:
    """Retornos TWR dos períodos 1..n (NaN onde o patrimônio anterior é zero)."""
    prev = w[:-1]
    with np.errstate(divide="ignore", invalid="ignore"):
        r = np.where(prev > _EPS, (w[1:] - f[1:]) / prev - 1.0, np.nan)
    return np.asarray(r, dtype=np.float64)


def _drawdown_index(r: Arr) -> tuple[Arr, Arr]:
    """Índice de cota (começa em 1) e drawdown (0 a −1) a partir dos retornos TWR."""
    with np.errstate(divide="ignore"):
        logs = np.log1p(np.where(np.isnan(r), 0.0, r))
    idx = np.exp(np.concatenate(([0.0], np.cumsum(logs))))
    peak = np.maximum.accumulate(idx)
    with np.errstate(invalid="ignore", divide="ignore"):
        dd = np.where(peak > 0, idx / peak - 1.0, 0.0)
    return idx, np.asarray(dd, dtype=np.float64)


def _metrics_core(w: Arr, f: Arr, t_years: Arr, ppy: int, cash_pa: float) -> dict[str, float]:
    n = len(w) - 1
    r = _twr_returns(w, f)
    valid = ~np.isnan(r)
    nv = int(valid.sum())
    years = n / ppy
    m: dict[str, float] = {"years": years}
    m["final"] = float(w[-1])
    m["invested"] = float(f.sum())
    m["gain"] = m["final"] - m["invested"]
    m["contributed"] = float(f[f > 0].sum())
    m["withdrawn"] = float(-f[f < 0].sum()) + 0.0

    with np.errstate(divide="ignore"):
        logs = np.log1p(r[valid])
    total_log = float(logs.sum()) if nv else math.nan
    m["twr_pa"] = math.expm1(total_log * ppy / nv) if nv else math.nan
    if n > 0 and w[0] > _EPS and not np.any(np.abs(f[1:]) > 1e-12) and w[-1] >= 0:
        m["cagr"] = float((w[-1] / w[0]) ** (1.0 / years) - 1.0)
    else:
        m["cagr"] = m["twr_pa"]
    m["vol_pa"] = float(np.std(r[valid], ddof=1) * math.sqrt(ppy)) if nv >= 2 else math.nan
    m["cash_pa"] = cash_pa
    vol = m["vol_pa"]
    m["sharpe"] = (m["twr_pa"] - cash_pa) / vol if vol and vol > 0 else math.nan

    cflows = -f.copy()
    cflows[-1] += w[-1]
    m["irr_pa"] = _xirr_core(t_years, cflows) if n > 0 else math.nan

    idx, dd = _drawdown_index(r)
    trough = int(np.argmin(dd))
    m["max_dd"] = float(dd[trough])
    if dd[trough] >= 0:
        m["recovery_periods"] = 0.0
    else:
        peak_val = float(np.max(idx[: trough + 1]))
        after = np.nonzero(idx[trough + 1 :] >= peak_val * (1 - 1e-12))[0]
        m["recovery_periods"] = float(after[0] + 1) if after.size else math.nan
    gain = w - np.cumsum(f)
    m["max_dd_money"] = float(np.min(gain - np.maximum.accumulate(gain)))

    win = ppy
    if n >= win:
        cum = np.concatenate(
            ([0.0], np.cumsum(np.where(valid, np.log1p(np.where(valid, r, 0)), 0)))
        )
        bad = np.concatenate(([0], np.cumsum(~valid)))
        s = cum[win:] - cum[:-win]
        ok = (bad[win:] - bad[:-win]) == 0
        rets = np.expm1(s[ok])
        if rets.size:
            m["worst_12m"] = float(rets.min())
            m["best_12m"] = float(rets.max())
            m["pct_positive_12m"] = float((rets > 0).mean())
    for k in ("worst_12m", "best_12m", "pct_positive_12m"):
        m.setdefault(k, math.nan)
    return m


def _cash_pa(cash: Arr | None, ppy: int) -> float:
    if cash is None:
        return 0.0
    c = cash[~np.isnan(cash)]
    if c.size == 0:
        return 0.0
    return float(math.expm1(np.log1p(c).sum() * ppy / c.size))


def metrics_from_wealth(
    wealth: pd.Series, flows: pd.Series, periods_per_year: int, cash: pd.Series | None = None
) -> dict[str, float]:
    """Métricas de Result.metrics a partir de uma trajetória (reaproveitado pelo otimizador).

    ``wealth`` e ``flows`` têm as mesmas datas d₀…dₙ (patrimônio depois do fluxo da data; ver o
    topo do módulo). ``cash`` são os retornos do caixa por período, datados no fim do período
    (alinhados a d₁…dₙ); sem ``cash``, o Sharpe é contra 0.
    """
    w = wealth.to_numpy(dtype=np.float64)
    f = flows.reindex(wealth.index).fillna(0.0).to_numpy(dtype=np.float64)
    if isinstance(wealth.index, pd.DatetimeIndex):
        t = _year_fractions(wealth.index)
    else:
        t = np.arange(len(w), dtype=np.float64) / periods_per_year
    c: Arr | None = None
    if cash is not None:
        if len(cash) == len(w) - 1 and not cash.index.equals(wealth.index[1:]):
            c = cash.to_numpy(dtype=np.float64)
        else:
            c = cash.reindex(wealth.index[1:]).to_numpy(dtype=np.float64)
    return _metrics_core(w, f, t, periods_per_year, _cash_pa(c, periods_per_year))


# --- simulação --------------------------------------------------------------------------------
@dataclass
class _Plan:
    """Fluxos já resolvidos para uma janela de n períodos (datas 0..n)."""

    fixed: Arr  # fluxo agendado por data (estratégias de valor conhecido)
    mode: Literal["fixed", "va", "wpct"]
    sched: npt.NDArray[np.bool_]  # datas com fluxo dinâmico (va/wpct)
    va_target: Arr  # meta do value averaging
    wpct: float  # fração do saldo retirada (withdrawal_pct)
    via: bool  # aporte vai para os ativos abaixo do alvo
    withdrawal: bool  # estratégia de retirada (para de retirar ao zerar)


def _schedule(n: int, start: int, every: int) -> npt.NDArray[np.bool_]:
    s = np.zeros(n + 1, dtype=bool)
    s[start:n:every] = True  # datas start, start+every, … < n
    return s


def _index_factor(n: int, ppy: int, growth_pa: float | None, infl: Arr | None) -> Arr:
    """Fator de reajuste por data 0..n (1 em d₀)."""
    if growth_pa is not None:
        return np.asarray((1.0 + growth_pa) ** (np.arange(n + 1) / ppy), dtype=np.float64)
    if infl is not None:
        return np.concatenate(([1.0], np.cumprod(1.0 + np.nan_to_num(infl[:n]))))
    return np.ones(n + 1)


def _build_plan(
    c: Contribution, n: int, ppy: int, infl: Arr | None, flow_pos: list[tuple[int, float]]
) -> _Plan:
    every = max(1, int(c.every))
    fixed = np.zeros(n + 1)
    sched = np.zeros(n + 1, dtype=bool)
    va = np.zeros(0)
    mode: Literal["fixed", "va", "wpct"] = "fixed"
    wpct = 0.0
    kind = c.kind
    if kind == "lump":
        fixed[0] = c.initial
    elif kind == "recurring":
        fixed[_schedule(n, 0, every)] = c.amount
    elif kind == "recurring_indexed":
        s = _schedule(n, 0, every)
        fixed[s] = c.amount * _index_factor(n, ppy, c.growth_pa, infl)[s]
    elif kind in ("lump_recurring", "rebalance_via_contribution"):
        fixed[0] = c.initial
        fixed[_schedule(n, every, every)] = c.amount
    elif kind == "dca":
        idx = np.nonzero(_schedule(n, 0, every))[0][: max(1, int(c.parcels))]
        fixed[idx] = c.initial / max(1, int(c.parcels))
    elif kind == "flow":
        fixed[0] = c.initial
        for k, v in flow_pos:
            fixed[k] += v
    elif kind == "value_averaging":
        mode = "va"
        sched = _schedule(n, 0, every)
        g = (1.0 + c.target_growth_pa) ** (1.0 / ppy)
        ks = np.arange(n + 1, dtype=np.float64)
        base = c.initial * g**ks
        # amount·Σⱼ₌₁..ₖ g^(k−j) = amount·(g^k − 1)/(g − 1)
        extra = c.amount * ((g**ks - 1.0) / (g - 1.0) if abs(g - 1.0) > 1e-15 else ks)
        va = np.asarray(base + extra, dtype=np.float64)
    elif kind == "withdrawal_fixed_real":
        fixed[0] = c.initial
        s = _schedule(n, every, every)
        fixed[s] = -c.amount * _index_factor(n, ppy, c.growth_pa, infl)[s]
    elif kind == "withdrawal_pct":
        mode = "wpct"
        fixed[0] = c.initial
        sched = _schedule(n, every, every)
        wpct = min(1.0, c.withdrawal_pct_pa * every / ppy)
    else:  # pragma: no cover - Literal cobre todos
        raise ValueError(f"estratégia desconhecida: {kind}")
    return _Plan(
        fixed=fixed,
        mode=mode,
        sched=sched,
        va_target=va,
        wpct=wpct,
        via=kind == "rebalance_via_contribution",
        withdrawal=kind in ("withdrawal_fixed_real", "withdrawal_pct"),
    )


def _alloc_via(h: Arr, w: Arr, amount: float) -> Arr:
    """Divide o aporte entre os ativos abaixo do alvo (proporcional ao déficit), sem vender;
    se o aporte cobrir todos os déficits, o resto segue os pesos-alvo."""
    total = h.sum() + amount
    deficit = np.maximum(w * total - h, 0.0)
    need = deficit.sum()
    if need <= _EPS:
        return w * amount
    if need >= amount:
        return np.asarray(deficit * (amount / need), dtype=np.float64)
    return np.asarray(deficit + w * (amount - need), dtype=np.float64)


def _simulate(
    r: Arr, w: Arr, plan: _Plan, reb: Rebalance, cost: float
) -> tuple[Arr, Arr, Arr, float, bool]:
    """Núcleo: patrimônio (n+1), fluxos efetivos (n+1), posições (n+1 × ativos), custos, esgotou."""
    n, na = r.shape
    wealth = np.zeros(n + 1)
    flows = np.zeros(n + 1)
    hold = np.zeros((n + 1, na))
    h = np.zeros(na)
    costs = 0.0
    depleted = False
    reb_kind = "none" if plan.via else reb.kind
    every = max(1, int(reb.every))
    for k in range(n + 1):
        if k:
            h = h * (1.0 + r[k - 1])
        s = float(h.sum())
        f = 0.0
        if not depleted:
            if plan.mode == "va":
                f = float(plan.va_target[k]) - s if plan.sched[k] else 0.0
            elif plan.mode == "wpct" and plan.sched[k]:
                f = -plan.wpct * s
            else:
                f = float(plan.fixed[k])
        if f > 0:
            h = h + (_alloc_via(h, w, f) if plan.via and s > _EPS else w * f)
            if cost:
                c = cost * f
                h = h * ((s + f - c) / (s + f))
                costs += c
        elif f < 0:
            want = -f
            out = min(want, s)
            if s > _EPS:
                h = h * ((s - out) / s)
            f = -out
            if cost and out > 0:
                s2 = float(h.sum())
                c = min(cost * out, s2)
                if s2 > 0:
                    h = h * ((s2 - c) / s2)
                costs += c
            if plan.withdrawal and (want > out + _EPS or float(h.sum()) <= _EPS):
                depleted = True
                h = np.zeros(na)
        if 0 < k < n and reb_kind != "none":
            s = float(h.sum())
            if s > _EPS:
                if reb_kind == "periodic":
                    do = k % every == 0
                else:
                    do = float(np.max(np.abs(h / s - w))) > reb.band + 1e-12
                if do:
                    turnover = float(np.abs(w * s - h).sum())
                    c = cost * turnover
                    h = w * (s - c)
                    costs += c
        wealth[k] = h.sum()
        flows[k] = f
        hold[k] = h
    return wealth, flows, hold, costs, depleted


def _prepare(
    returns: pd.DataFrame, weights: dict[str, float]
) -> tuple[list[str], Arr, Arr, list[str]]:
    notes: list[str] = []
    if not isinstance(returns.index, pd.DatetimeIndex):
        raise ValueError("a matriz de retornos precisa de índice de datas")
    if not returns.index.is_monotonic_increasing:
        raise ValueError("as datas da matriz de retornos precisam estar em ordem crescente")
    missing = [a for a in weights if a not in returns.columns]
    if missing:
        raise ValueError(f"ativos sem série na matriz de retornos: {', '.join(missing)}")
    if any(v < 0 for v in weights.values()):
        raise ValueError("pesos negativos não são suportados (sem venda a descoberto)")
    assets = [a for a, v in weights.items() if v > 0]
    if not assets:
        raise ValueError("a carteira não tem nenhum peso positivo")
    w = np.array([weights[a] for a in assets], dtype=np.float64)
    total = float(w.sum())
    if abs(total - 1.0) > 1e-6:
        notes.append(f"Pesos somavam {_pct(total)}; normalizados para 100%.")
    w = w / total
    r = returns[assets].to_numpy(dtype=np.float64)
    gaps = [a for a, bad in zip(assets, np.isnan(r).any(axis=0), strict=True) if bad]
    if gaps:
        raise ValueError(f"lacunas (NaN) nos retornos de: {', '.join(gaps)}")
    return assets, w, r, notes


def _aligned(s: pd.Series | None, index: pd.DatetimeIndex) -> Arr | None:
    if s is None:
        return None
    return np.asarray(s.reindex(index).to_numpy(dtype=np.float64), dtype=np.float64)


def _flow_positions(
    c: Contribution, dates: pd.DatetimeIndex, notes: list[str]
) -> list[tuple[int, float]]:
    """Leva cada (data, valor) à última data do resultado que não seja posterior a ela."""
    out: list[tuple[int, float]] = []
    ignored = 0
    for d, v in c.flow:
        ts = pd.Timestamp(d)
        if ts > dates[-1]:
            ignored += 1
            continue
        k = max(0, int(dates.searchsorted(ts, side="right")) - 1)
        out.append((k, float(v)))
    if ignored:
        notes.append(f"{ignored} fluxo(s) depois do fim do período foram ignorados.")
    if any(pd.Timestamp(d) < dates[0] for d, _ in c.flow):
        notes.append("Fluxos anteriores ao início foram levados para a data inicial.")
    return out


def _strategy_notes(c: Contribution, inflation: Arr | None, reb: Rebalance) -> list[str]:
    notes: list[str] = []
    indexed = c.kind in ("recurring_indexed", "withdrawal_fixed_real")
    if indexed:
        if c.growth_pa is not None:
            notes.append(f"Valores reajustados a {_pct(c.growth_pa)} a.a. (premissa do usuário).")
        elif inflation is not None:
            if np.isnan(inflation).any():
                notes.append("Série de inflação com lacunas: meses sem dado contam como 0%.")
            notes.append("Valores reajustados pela inflação acumulada do painel.")
        else:
            notes.append("Sem série de inflação nem crescimento informado: valores SEM reajuste.")
    if c.kind == "rebalance_via_contribution" and reb.kind != "none":
        notes.append(
            "Rebalanceamento só pelos aportes (sem vendas): regra de rebalanceamento ignorada."
        )
    if c.kind == "dca":
        notes.append("DCA: o valor ainda não aplicado fica fora da carteira, sem render.")
    if c.kind == "value_averaging":
        notes.append(
            f"Value averaging (Edleson): meta crescendo {_pct(c.target_growth_pa)} a.a.; "
            "aporte = meta − patrimônio (negativo = resgate)."
        )
    return notes


def run(
    returns: pd.DataFrame,
    weights: dict[str, float],
    *,
    rebalance: Rebalance = Rebalance(),
    contribution: Contribution = Contribution(),
    periods_per_year: int = 12,
    cash: pd.Series | None = None,
    inflation: pd.Series | None = None,
    cost: float = 0.0,  # custo por giro (fração do valor negociado), ex.: 0,001
) -> Result:
    """Simula a carteira (pesos somam 1) sobre `returns` (períodos × ativos).

    ``cash`` e ``inflation``: retornos por período (mesmo índice de ``returns``). Datas, timing
    dos fluxos e definições das métricas: ver o topo do módulo. Num painel REAL (já deflacionado)
    não passe ``inflation`` para as estratégias reajustadas: o valor fixo já é real.
    """
    if returns.empty:
        raise ValueError("matriz de retornos vazia")
    assets, w, r, notes = _prepare(returns, weights)
    idx = pd.DatetimeIndex(returns.index)
    dates = pd.DatetimeIndex([_start_date(idx, periods_per_year), *idx])
    infl = _aligned(inflation, idx)
    cash_arr = _aligned(cash, idx)
    n = len(idx)
    flow_pos = _flow_positions(contribution, dates, notes)
    plan = _build_plan(contribution, n, periods_per_year, infl, flow_pos)
    wealth, flows, hold, costs, depleted = _simulate(r, w, plan, rebalance, cost)
    metrics = _metrics_core(
        wealth,
        flows,
        _year_fractions(dates),
        periods_per_year,
        _cash_pa(cash_arr, periods_per_year),
    )
    metrics["costs"] = costs
    metrics["depleted"] = 1.0 if depleted else 0.0
    twr = _twr_returns(wealth, flows)
    _, dd = _drawdown_index(twr)
    with np.errstate(invalid="ignore", divide="ignore"):
        wts = np.where(wealth[:, None] > _EPS, hold / wealth[:, None], 0.0)

    notes += _strategy_notes(contribution, infl, rebalance)
    notes.append(
        f"Período: {dates[0]:%d/%m/%Y} a {dates[-1]:%d/%m/%Y} ({n} períodos, "
        f"{fmt.num(n / periods_per_year, 1)} anos)."
    )
    notes.append("Antes do IR; " + (f"custo de {_pct(cost)} por giro." if cost else "sem custos."))
    if cash is None:
        notes.append("Sem série de caixa: Sharpe calculado contra 0%.")
    elif cash_arr is not None and np.isnan(cash_arr).any():
        notes.append("Série de caixa com lacunas: taxa anual calculada só nos períodos com dado.")
    if depleted:
        notes.append("O patrimônio se esgotou: as retiradas pararam.")

    return Result(
        wealth=pd.Series(wealth, index=dates, name="patrimônio"),
        invested=pd.Series(np.cumsum(flows), index=dates, name="aportado"),
        drawdown=pd.Series(dd, index=dates, name="drawdown"),
        weights=pd.DataFrame(wts, index=dates, columns=assets),
        flows=pd.Series(flows, index=dates, name="fluxo"),
        metrics=metrics,
        twr=pd.Series(twr, index=idx, name="twr"),
        assumptions=notes,
    )


@dataclass
class RollingResult:
    years: int
    table: pd.DataFrame  # índice = início; colunas = as métricas de Result.metrics
    paths: (
        pd.DataFrame
    )  # colunas = início; linhas = 0..n períodos; patrimônio / total aportado × 100
    independent: float  # nº de janelas independentes ≈ períodos / (anos × períodos_por_ano)
    notes: list[str] = field(default_factory=list)


def rolling(
    returns: pd.DataFrame,
    weights: dict[str, float],
    *,
    years: int,
    rebalance: Rebalance = Rebalance(),
    contribution: Contribution = Contribution(),
    periods_per_year: int = 12,
    cash: pd.Series | None = None,
    inflation: pd.Series | None = None,
    step: int = 1,
    cost: float = 0.0,
) -> RollingResult:
    """A mesma estratégia começando em cada período possível (janelas de `years` anos).

    Janela s usa os retornos s … s + years·ppy − 1; datas d₀ de cada janela no índice da tabela.
    ``paths`` divide o patrimônio pelo total aportado até a data (aportes brutos) × 100.
    Fluxos personalizados (``flow``) não fazem sentido em janelas móveis e são ignorados.
    """
    if returns.empty:
        raise ValueError("matriz de retornos vazia")
    _, w, r, notes = _prepare(returns, weights)
    idx = pd.DatetimeIndex(returns.index)
    dates = pd.DatetimeIndex([_start_date(idx, periods_per_year), *idx])
    length = int(years * periods_per_year)
    total = len(idx)
    independent = total / length if length > 0 else math.nan
    infl = _aligned(inflation, idx)
    cash_arr = _aligned(cash, idx)
    t_all = _year_fractions(dates)
    starts = list(range(0, total - length + 1, max(1, step))) if length > 0 else []
    cols = [*_METRIC_KEYS, "contributed", "withdrawn", "costs", "depleted", "cash_pa"]
    if contribution.flow:
        notes.append("Fluxos datados ignorados nas janelas móveis (só o valor inicial vale).")
        contribution = Contribution(
            kind=contribution.kind,
            initial=contribution.initial,
            amount=contribution.amount,
            every=contribution.every,
            parcels=contribution.parcels,
            growth_pa=contribution.growth_pa,
            target_growth_pa=contribution.target_growth_pa,
            withdrawal_pct_pa=contribution.withdrawal_pct_pa,
        )
    if not starts:
        notes.append(
            f"Dados insuficientes: {total} períodos, menos que uma janela de {years} anos "
            f"({length} períodos)."
        )
        return RollingResult(
            years=years,
            table=pd.DataFrame(columns=cols, dtype=float),
            paths=pd.DataFrame(index=pd.RangeIndex(length + 1 if length > 0 else 0)),
            independent=independent,
            notes=notes,
        )
    rows: list[dict[str, float]] = []
    paths = np.empty((length + 1, len(starts)))
    for j, s in enumerate(starts):
        sl_infl = infl[s : s + length] if infl is not None else None
        plan = _build_plan(contribution, length, periods_per_year, sl_infl, [])
        wealth, flows, _, costs, depleted = _simulate(r[s : s + length], w, plan, rebalance, cost)
        t = t_all[s : s + length + 1] - t_all[s]
        c_pa = _cash_pa(
            cash_arr[s : s + length] if cash_arr is not None else None, periods_per_year
        )
        m = _metrics_core(wealth, flows, t, periods_per_year, c_pa)
        m["costs"] = costs
        m["depleted"] = 1.0 if depleted else 0.0
        rows.append(m)
        contributed = np.cumsum(np.maximum(flows, 0.0))
        with np.errstate(invalid="ignore", divide="ignore"):
            paths[:, j] = np.where(contributed > _EPS, wealth / contributed * 100.0, np.nan)
    start_dates = dates[starts]
    table = pd.DataFrame(rows, index=start_dates, columns=cols)
    table.index.name = "início"
    notes.append(
        f"{len(starts)} janelas de {years} anos (passo de {step} período(s)), "
        f"≈ {fmt.num(independent, 1)} independentes: janelas sobrepostas não são evidências separadas."
    )
    notes.append("Antes do IR; " + (f"custo de {_pct(cost)} por giro." if cost else "sem custos."))
    notes += _strategy_notes(contribution, infl, rebalance)
    return RollingResult(
        years=years,
        table=table,
        paths=pd.DataFrame(paths, index=pd.RangeIndex(length + 1), columns=start_dates),
        independent=independent,
        notes=notes,
    )


def crisis_replay(
    returns: pd.DataFrame,
    weights: dict[str, float],
    crisis: Crisis,
    *,
    recovery_months: int = 24,
    rebalance: Rebalance = Rebalance(),
    contribution: Contribution = Contribution(),
    periods_per_year: int = 12,
    cash: pd.Series | None = None,
    inflation: pd.Series | None = None,
    cost: float = 0.0,
) -> Result:
    """Simula a carteira só no recorte da crise (início → fim + ``recovery_months`` meses).

    Métricas extras: ``crisis_dd`` (pior drawdown até o fim da crise), ``recovered`` (1 se a cota
    voltou ao pico anterior dentro do recorte) e ``coverage`` (fração do recorte com dados).
    Lança ValueError se a matriz não tem nenhum período dentro da crise.
    """
    limit = crisis.end + pd.DateOffset(months=recovery_months)
    idx = pd.DatetimeIndex(returns.index)
    mask = (idx >= crisis.start) & (idx <= limit)
    sub = returns.loc[mask]
    if sub.empty or sub.index[0] > crisis.end:
        raise ValueError(f"sem dados no período da crise “{crisis.name}”")
    res = run(
        sub,
        weights,
        rebalance=rebalance,
        contribution=contribution,
        periods_per_year=periods_per_year,
        cash=cash,
        inflation=inflation,
        cost=cost,
    )
    in_crisis = res.drawdown.loc[: crisis.end]
    res.metrics["crisis_dd"] = float(in_crisis.min())
    trough_at = res.drawdown.loc[: crisis.end].idxmin()
    after = res.drawdown.loc[trough_at:]
    res.metrics["recovered"] = 1.0 if (in_crisis.min() >= 0 or (after >= -1e-12).any()) else 0.0
    expected = len(pd.date_range(crisis.start, limit, freq="ME")) if periods_per_year == 12 else 0
    res.metrics["coverage"] = min(1.0, len(sub) / expected) if expected else 1.0
    res.assumptions.insert(
        0,
        f"Crise: {crisis.name} — {crisis.start:%m/%Y} a {crisis.end:%m/%Y}, mais "
        f"{recovery_months} meses de recuperação. {crisis.description}",
    )
    if res.metrics["coverage"] < 0.999:
        res.assumptions.append("Os dados não cobrem todo o recorte da crise.")
    return res
