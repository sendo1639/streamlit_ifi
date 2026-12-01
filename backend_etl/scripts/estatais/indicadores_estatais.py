"""
Indicadores de saúde financeira e risco fiscal das estatais federais
====================================================================
Painel aprovado em 01/12/2026 (Desktop/Estatais_2/03_Metodologia/
selecao_de_indicadores.md): 16 indicadores do núcleo + complementares, com
classificação de risco 1 (baixo) a 5 (alto) em duas escalas:
  - FMI: limiares indicativos da SOE Health Check Tool (2021, fig. A2.5);
  - BR: posição entre as companhias abertas não financeiras do país (CVM, DFP
    2023–2025; benchmark_cvm.py). Estende o critério do FMI no Quirguistão
    (SIP/2025/083, p.12–13: cat. 1 = percentil 90, cat. 2 = mediana) aos limites
    de baixo: cat. 3 até o 1º quartil, cat. 4 até o percentil 10, cat. 5 = 10% piores.

Fontes (locais; as tabelas de estatais do BigQuery expiraram):
  - SIEST anual 2008–2024, plano de 6 dígitos (Estatais_Dados_historicos___1988___2025.xlsx);
    códigos conferidos por identidades contábeis em 01/12/2026 (AT = AC + ANC;
    "passivo total" 299999 = PC + PNC + PL; despesas com sinal negativo).
  - SIEST trimestral 2025, plano de 9 dígitos (Dados_contabeis_2025_extracao_02.06.26.xlsx).
  - Índice de Basileia: rubrica 971200 (2016–2024) e 590704000 (2025, Informações Adicionais).
  - Informes das empresas (prévia): contas_informes.csv, só para períodos sem SIEST.
  - Quadro de pessoal da SEST (dez/2016–dez/2025).

Convenções:
  - Valores em R$ mil; indicadores em R$ mi quando monetários.
  - Fluxos em 12 meses: acumulado do ano + anual anterior − mesmo período do ano
    anterior; sem o ano anterior trimestral (2025), o acumulado é anualizado
    (coluna base_12m = "anualizado").
  - Grupos de análise: BAN (bancos e Finep), DEP (dependentes do Tesouro), ND.
  - Grupos econômicos (BB, BNDES, Caixa, NAV, ENBPar, Petrobras): consolidado.

Uso:
    python indicadores_estatais.py [--saida PASTA]
"""
from __future__ import annotations

import argparse
import sys
import warnings
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

AQUI = Path(__file__).resolve().parent
REPO = AQUI.parents[2]
sys.path.insert(0, str(AQUI / "demonstrativos"))
from mapear import CONTAS  # noqa: E402

warnings.filterwarnings("ignore", "This pattern is interpreted as a regular expression")
DATA = REPO / "data" / "processed"
ARQ_HIST = DATA / "Estatais_Dados_historicos___1988___2025.xlsx"
ARQ_2025 = DATA / "Dados_contabeis_2025_extracao_02.06.26.xlsx"
ARQ_CAD = DATA / "sest-identificacao-empresas-ativas.csv"
ARQ_PESSOAL = DATA / "Quantitativo_de_Pessoal_das_Estatais___Demanda_de_Cidadao_2016_12_a_2025_12.xlsx"
ARQ_BENCH = DATA / "benchmark_cvm_contas.csv"
ARQ_INFORMES = Path(r"U:\NovaRede_IFI\Dados\Desenvolvimento\EmpresasEstatais\contas_contábeis_pdf\contas_informes.csv")

# ─── Empresas ────────────────────────────────────────────────────────────────
# Nome no SIEST (maiúsculas) → nome na série. Grupos econômicos: o consolidado
# prevalece sobre a controladora individual (somar dobraria os valores).
CANON = {
    "GRUPO BB": "BB", "BB (GRUPO)": "BB", "GRUPO BNDES": "BNDES", "BNDES (GRUPO)": "BNDES",
    "GRUPO CAIXA": "CAIXA", "CAIXA (GRUPO)": "CAIXA", "GR. PETROBRAS": "PETROBRAS",
    "PETROBRAS (GRUPO)": "PETROBRAS", "GRUPO ENBPAR": "ENBPAR", "ENBPAR (GRUPO)": "ENBPAR",
    "GRUPO NAV BRASIL": "NAV BRASIL", "NAV BRASIL (GRUPO)": "NAV BRASIL",
    "EPL": "INFRA S.A.", "VALEC": "INFRA S.A.",
}
EMPRESAS = {
    "ABGF", "AMAZUL", "APS", "BASA", "BNB", "CBTU", "CDC", "CDP", "CDRJ", "CEAGESP",
    "CEASAMINAS", "CEITEC", "CMB", "CODEBA", "CODERN", "CODESA", "CODEVASF", "CONAB",
    "CONCEIÇÃO", "CPRM", "DATAPREV", "EBC", "EBSERH", "ECT", "EMBRAPA", "EMGEA", "EMGEPRON",
    "ENBPAR", "EPE", "FINEP", "BB", "BNDES", "CAIXA", "NAV BRASIL", "HCPA", "HEMOBRÁS",
    "IMBEL", "INFRA S.A.", "INFRAERO", "NUCLEP", "PETROBRAS", "PPSA", "SERPRO", "TELEBRAS",
    "TRENSURB",
}
BANCOS = {"BB", "BNDES", "CAIXA", "BNB", "BASA", "FINEP"}
# Mínimo regulatório de Basileia com adicionais (STN, RRFU 2025 p.37): 10,5%; BB e Caixa (D-SIB) 11,5%
BASILEIA_MIN = {"BB": 11.5, "CAIXA": 11.5}


def canon(nome: str) -> str:
    n = str(nome).strip().upper()
    return CANON.get(n, n)


def eh_grupo(nome: str) -> bool:
    n = str(nome).strip().upper()
    return n.startswith(("GRUPO ", "GR. ")) or "(GRUPO)" in n


# ─── Contas: SIEST anual 2008–2024 (6 dígitos) ──────────────────────────────
B, D, F, V = "Balanço", "DRE", "Fluxo de Caixa", "DVA"
# conta → [(plano, rubricas, leiaute)]; leiaute: None = todos, "ban" = bancos, "nf" = demais.
# Rubricas de eras diferentes (ex.: 362000 até 2015, 405000 desde 2016) não se
# sobrepõem: soma-se a lista e vale a que existir no ano.
HIST6 = {
    "AT": [(B, [199999], None)], "AC": [(B, [110000], None)], "Disp": [(B, [111000], None)],
    "Estoques": [(B, [113000], None)], "ANC": [(B, [120000], None)], "Imob": [(B, [133000], None)],
    "Intang": [(B, [134000], None)], "PC": [(B, [210000], None)], "PNC": [(B, [220000], None)],
    "PL": [(B, [250000], None)], "CapSocial": [(B, [251000], None)],
    "ResLucros": [(B, [252300], None)], "LucrosAcum": [(B, [253000, 255000], None)],
    "AFAC_PL": [(B, [253100], None)], "AFAC_PNC": [(B, [222000], None)],
    "Divida": [(B, [211000, 213000, 214000, 221000, 223000, 227000], "nf")],
    "Basileia": [(B, [971200], "ban")],
    "RB": [(D, [310000], None)], "RL": [(D, [330000], None)], "CMV": [(D, [340000], None)],
    "LB": [(D, [350000], None)], "LARF": [(D, [404000], None)],
    "ResFin": [(D, [405000, 362000], None)], "RF": [(D, [405100, 362100], None)],
    "DF": [(D, [405200, 362200], None)], "Subv": [(D, [407000], None)],
    "LAIR": [(D, [440000], None)], "IR": [(D, [450000, 460000], None)], "LLE": [(D, [500000], None)],
    "FCO": [(F, [230000], None)], "DA": [(F, [210100], None)], "CaixaFim": [(F, [700000], None)],
    "Capex": [(F, [300200, 300700], "nf")], "FCI": [(F, [300999], "nf")], "FCF": [(F, [400999], "nf")],
    "Dividendos": [(F, [400400], "nf"), (F, [311000], "ban")],
    "DivUniao": [(F, [400411, 400421], "nf"), (F, [311110, 311210], "ban")],
    "Aportes": [(F, [400600, 400700], "nf"), (F, [312000, 315000, 316000], "ban")],
    "SubvCusteio": [(F, [400800], "nf")],
    "VA": [(V, [610000], "nf"), (V, [170000], "ban")],
    "VA_Pessoal": [(V, [630000], "nf"), (V, [181000], "ban")],
    "VA_Impostos": [(V, [640000], "nf"), (V, [182000], "ban")],
    "VA_CapTerc": [(V, [650000], "nf")],
    "VA_CapProp": [(V, [660000, 670000], "nf"), (V, [184000, 185000, 189000, 190000], "ban")],
}
# ─── Contas: SIEST trimestral 2025+ (9 dígitos) = mapear.CONTAS + extras ────
SIEST9 = {k: cods for k, (_, cods) in CONTAS.items()} | {
    "ResLucros": [130707000], "AFAC_PL": [132200000], "AFAC_PNC": [120116250, 120216250],
    "DivUniao": [330022010, 330025010], "SubvCusteio": [330040000],
}
FLUXOS = ["RB", "RL", "CMV", "LB", "LARF", "ResFin", "RF", "DF", "Subv", "LAIR", "IR", "LLE",
          "FCO", "DA", "Capex", "FCI", "Dividendos", "DivUniao", "Aportes", "SubvCusteio", "FCF",
          "VA", "VA_Pessoal", "VA_Impostos", "VA_CapTerc", "VA_CapProp"]


def log(msg: str) -> None:
    print(msg, flush=True)


def carregar_hist() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """(contas 2008–2024, Basileia 2025, cadastro empresa×ano com dependência e setor)."""
    log("Histórico SIEST (anual)...")
    h = pd.read_excel(ARQ_HIST, usecols=["exercicio", "periodicidade", "sigla_empresa", "dependencia",
                                         "setor", "nome_tipo_plano_contas", "rubrica", "valor"])
    h = h[h.exercicio >= 2008]
    h["plano"] = h.nome_tipo_plano_contas.replace({"Fluxo Cx": "Fluxo de Caixa"})
    h["origem"] = h.sigla_empresa.astype(str).str.strip()
    h["empresa"] = h.origem.map(canon)
    h["tri"] = h.periodicidade.astype(str).str[0].replace({"A": "4"}).astype(int)
    cad = (h.groupby(["empresa", "exercicio"])
           .agg(dependencia=("dependencia", lambda s: s.mode().iat[0] if s.notna().any() else None),
                setor=("setor", lambda s: s.mode().iat[0] if s.notna().any() else None))
           .reset_index().rename(columns={"exercicio": "ano"}))
    # Basileia 2025 (Informações Adicionais, em milésimos de ponto percentual)
    bas = h[(h.exercicio == 2025) & (h.rubrica == 590704000)]
    bas = bas.assign(ano=2025, conta="Basileia", valor_mil=bas.valor, fonte="SIEST trimestral")
    a = h[h.exercicio.between(2008, 2024)]
    ban = a.empresa.isin(BANCOS)
    partes = []
    for conta, defs in HIST6.items():
        for plano, cods, lei in defs:
            m = (a.plano == plano) & a.rubrica.isin(cods)
            m &= ban if lei == "ban" else ~ban if lei == "nf" else True
            s = a[m].groupby(["origem", "empresa", "exercicio"]).valor.sum(min_count=1)
            partes.append(s.rename("valor_mil").reset_index().assign(conta=conta))
    c = pd.concat(partes).groupby(["origem", "empresa", "exercicio", "conta"]).valor_mil.sum(min_count=1).reset_index()
    c = c.rename(columns={"exercicio": "ano"}).assign(tri=4, fonte="SIEST anual")
    c["valor_mil"] = c.valor_mil / 1000          # R$ → R$ mil
    c.loc[c.conta == "Basileia", "valor_mil"] *= 1000   # Basileia fica em milésimos de p.p. (convertida adiante)
    bas = bas[["origem", "empresa", "ano", "tri", "conta", "valor_mil", "fonte"]]
    return c, bas, cad


def carregar_2025() -> pd.DataFrame:
    log("SIEST trimestral 2025...")
    s = pd.read_excel(ARQ_2025, sheet_name="Base", usecols=["Exercício", "Periodicidade", "Empresa Abrev.",
                                                            "Cód. Conta", "Valor (Em R$mil)", "Momento Id."])
    s["tri"] = s.Periodicidade.astype(str).str[0].astype(int)
    s = s.sort_values("Momento Id.").drop_duplicates(["Empresa Abrev.", "Exercício", "tri", "Cód. Conta"], keep="last")
    mapa = pd.DataFrame([(k, c) for k, cods in SIEST9.items() for c in cods], columns=["conta", "Cód. Conta"])
    s = s.merge(mapa, on="Cód. Conta")
    s["origem"] = s["Empresa Abrev."].astype(str).str.strip()
    s["empresa"] = s.origem.map(canon)
    c = (s.groupby(["origem", "empresa", "Exercício", "tri", "conta"])["Valor (Em R$mil)"].sum(min_count=1)
         .rename("valor_mil").reset_index().rename(columns={"Exercício": "ano"}))
    return c.assign(fonte="SIEST trimestral")


def carregar_informes() -> pd.DataFrame:
    if not ARQ_INFORMES.exists():
        log(f"  (sem {ARQ_INFORMES.name}: rode demonstrativos/contas_informes.py)")
        return pd.DataFrame(columns=["origem", "empresa", "ano", "tri", "conta", "valor_mil", "fonte", "arquivo"])
    i = pd.read_csv(ARQ_INFORMES, sep=";")
    i["origem"] = i.empresa_siest
    i["empresa"] = i.empresa_siest.map(canon)
    return i[["origem", "empresa", "ano", "tri", "conta", "valor_mil", "fonte", "arquivo"]]


def montar_base() -> tuple[pd.DataFrame, pd.DataFrame]:
    """Base larga (empresa, ano, tri) × contas, com fonte; e o cadastro."""
    hist, bas25, cad = carregar_hist()
    s25 = carregar_2025()
    inf = carregar_informes()
    siest = pd.concat([hist, s25], ignore_index=True)
    siest = siest[siest.empresa.isin(EMPRESAS)]
    w = siest.pivot_table(index=["origem", "empresa", "ano", "tri", "fonte"], columns="conta",
                          values="valor_mil", aggfunc="sum").reset_index()
    # grupo (consolidado) > maior ativo, quando dois nomes de origem viram a mesma empresa
    w["_g"] = w.origem.map(eh_grupo)
    w = (w.sort_values(["_g", "AT"], ascending=False)
         .drop_duplicates(["empresa", "ano", "tri"]))
    # informes: só períodos sem SIEST
    inf = inf[inf.empresa.isin(EMPRESAS)]
    wi = inf.pivot_table(index=["origem", "empresa", "ano", "tri", "fonte", "arquivo"], columns="conta",
                         values="valor_mil", aggfunc="sum").reset_index()
    tem = set(zip(w.empresa, w.ano, w.tri))
    wi = wi[[k not in tem for k in zip(wi.empresa, wi.ano, wi.tri)]]
    w = pd.concat([w.drop(columns="_g"), wi], ignore_index=True).set_index(["empresa", "ano", "tri"]).sort_index()
    # Basileia 2025 vem do arquivo histórico, com outro nome de origem ("BB (Grupo)"): junta por empresa e período
    b25 = bas25[bas25.empresa.isin(EMPRESAS)].groupby(["empresa", "ano", "tri"]).valor_mil.first()
    w["Basileia"] = w.Basileia.fillna(b25.reindex(w.index))
    w["obs"] = ""
    # passivo exigível = PC + PNC (o "passivo total" 299999 do plano antigo inclui o PL)
    w["PT"] = w.PT.fillna(w.PC + w.PNC)
    w = _corrigir_escala_informes(w)
    w = _plausibilidade_informes(w)
    w = _basileia(w)
    w = _dividendos_uniao(w)
    log(f"  base: {w.index.get_level_values(0).nunique()} empresas, {len(w)} empresa-períodos "
        f"({(w.fonte.str.startswith('informe')).sum()} da prévia dos informes)")
    return w, cad


def _corrigir_escala_informes(w: pd.DataFrame) -> pd.DataFrame:
    """Informe com ativo ~1000× maior/menor que o período anterior: erro de unidade da
    empresa (ex.: CBTU 2T/3T2025 diz "Em Reais" e está em milhares) → corrige."""
    contas = [c for c in w.columns if c in SIEST9]
    for k in w.index[w.fonte.str.startswith("informe")]:
        emp, ano, tri = k
        ant = w.loc[emp]
        ant = ant[(ant.index.get_level_values(0) * 10 + ant.index.get_level_values(1)) < ano * 10 + tri].AT.dropna()
        if ant.empty or not w.at[k, "AT"]:
            continue
        r = ant.iat[-1] / w.at[k, "AT"]
        for fator in (1000, 1 / 1000):
            if fator / 3 < r < fator * 3:
                w.loc[k, contas] = w.loc[k, contas] * fator
                w.at[k, "obs"] += f"escala corrigida (×{fator:g}); "
    return w


ESTOQUES_CHECK = ["AT", "AC", "PC", "PNC", "PL", "Disp", "Imob"]
FLUXOS_CHECK = ["RL", "Subv", "CMV", "VA", "VA_Pessoal", "DA"]


def _plausibilidade_informes(w: pd.DataFrame) -> pd.DataFrame:
    """Descarta contas da prévia muito fora do padrão da própria empresa no SIEST
    (leitura errada do PDF): estoques fora de 0,2–5× o último valor do SIEST;
    fluxos estáveis fora de 0,4–2,5× o acumulado do mesmo trimestre do ano anterior.
    Só compara quando a referência é relevante (|ref| > 1% do ativo)."""
    siest = w[~w.fonte.str.startswith("informe")]
    for k in w.index[w.fonte.str.startswith("informe")]:
        emp, ano, tri = k
        if emp not in siest.index.get_level_values(0):
            continue
        hist = siest.loc[emp]
        hist = hist[[a * 10 + t < ano * 10 + tri for a, t in hist.index]]
        if hist.empty:
            continue
        at_ref = abs(hist.AT.dropna().iat[-1]) if hist.AT.notna().any() else np.nan
        fora = []
        for c in ESTOQUES_CHECK + FLUXOS_CHECK:
            v = w.at[k, c] if c in w else np.nan
            if pd.isna(v):
                continue
            if c in ESTOQUES_CHECK:
                ref, lo, hi = (hist[c].dropna().iat[-1] if hist[c].notna().any() else np.nan), 0.2, 5
            else:
                ref, lo, hi = (hist[c].get((ano - 1, tri), np.nan) if c in hist else np.nan), 0.4, 2.5
            if pd.isna(ref) or not abs(ref) > 0.01 * at_ref:
                continue
            if not lo <= abs(v) / abs(ref) <= hi:
                fora.append(c)
        if fora:
            w.loc[k, fora] = np.nan
            if "PC" in fora or "PNC" in fora:
                w.at[k, "PT"] = np.nan
            w.at[k, "obs"] += f"prévia: descartadas {', '.join(fora)} (fora do padrão); "
    return w


def _basileia(w: pd.DataFrame) -> pd.DataFrame:
    """Basileia vem em milésimos de p.p. (13723 = 13,723%). A Caixa no 3T/4T2025 veio em
    centésimos (1644 = 16,44%): valor < 3% só pode ser esse erro."""
    b = w["Basileia"] / 1000
    erro = b.notna() & (b > 0) & (b < 3)
    w["Basileia"] = b.where(~erro, w["Basileia"] / 100).where(b > 0)
    w.loc[erro, "obs"] += "Basileia em escala errada no SIEST (corrigida); "
    return w


def _dividendos_uniao(w: pd.DataFrame) -> pd.DataFrame:
    """Parcela da União nos dividendos: só o SIEST separa (desde 2020). Sem a separação
    (2016–2019 e informes), estima pela participação média da União nos dividendos
    pagos pela empresa (SIEST, anos com a separação); sem histórico, 100%."""
    a = w[(w.index.get_level_values("tri") == 4) & w.DivUniao.notna() & (w.Dividendos.fillna(0) != 0)]
    part = (a.DivUniao.groupby(level=0).sum() / a.Dividendos.groupby(level=0).sum()).clip(0, 1)
    falta = w.DivUniao.isna() & w.Dividendos.notna() & (w.index.get_level_values("ano") >= 2016)
    emp = w.index.get_level_values(0)
    w.loc[falta, "DivUniao"] = w.loc[falta, "Dividendos"] * emp[falta].map(part).fillna(1.0).to_numpy()
    w.loc[falta & (w.Dividendos != 0), "obs"] += "dividendos à União estimados; "
    return w


# ─── 12 meses ───────────────────────────────────────────────────────────────
def doze_meses(w: pd.DataFrame) -> pd.DataFrame:
    e, a, t = (w.index.get_level_values(n) for n in ("empresa", "ano", "tri"))
    fl = [c for c in FLUXOS if c in w]
    cur = w[fl].to_numpy(float)
    prev = w[fl].reindex(pd.MultiIndex.from_arrays([e, a - 1, t])).to_numpy(float)
    ann = w[fl].reindex(pd.MultiIndex.from_arrays([e, a - 1, np.full(len(t), 4)])).to_numpy(float)
    exato = cur + ann - prev
    tt = t.to_numpy()[:, None]
    res = np.where(tt == 4, cur, np.where(~np.isnan(exato), exato, cur * 4 / tt))
    x = w.copy()
    x[fl] = res
    ref = fl.index("LLE")
    x["base_12m"] = np.where(t == 4, "anual", np.where(~np.isnan(exato[:, ref]), "12 meses", "anualizado"))
    # PL no início da janela de 12 meses (mesmo trimestre do ano anterior; senão, fim do ano anterior)
    pl_t = w.PL.reindex(pd.MultiIndex.from_arrays([e, a - 1, t])).to_numpy(float)
    pl_a = w.PL.reindex(pd.MultiIndex.from_arrays([e, a - 1, np.full(len(t), 4)])).to_numpy(float)
    x["PL_ini"] = np.where(np.isnan(pl_t), pl_a, pl_t)
    # janelas de 3 anos (fluxos anuais dos dois anos anteriores + 12 meses atuais)
    for c in ("Dividendos", "LLE", "Aportes"):
        x[f"{c}_a1"] = w[c].reindex(pd.MultiIndex.from_arrays([e, a - 1, np.full(len(t), 4)])).to_numpy(float)
        x[f"{c}_a2"] = w[c].reindex(pd.MultiIndex.from_arrays([e, a - 2, np.full(len(t), 4)])).to_numpy(float)
    return x


# ─── Indicadores ────────────────────────────────────────────────────────────
def calcular(x: pd.DataFrame) -> pd.DataFrame:
    """Indicadores sobre uma base com fluxos de 12 meses (mesma função para estatais e CVM)."""
    g = lambda c: x[c].astype(float) if c in x else pd.Series(np.nan, index=x.index)  # noqa: E731

    def div(n, d, cond=None):
        r = n / d.where(d != 0)
        return r.where(cond) if cond is not None else r

    RL, LARF, LLE, PL, AT, PT = g("RL"), g("LARF"), g("LLE"), g("PL"), g("AT"), g("PT")
    AC, PC, DA, ResFin, Subv = g("AC"), g("PC"), g("DA"), g("ResFin"), g("Subv")
    o = pd.DataFrame(index=x.index)
    rl_pos = RL > 0
    # A. Relação com o Tesouro
    # Subvenção: nas não dependentes, ausência = zero; nas dependentes, ausência =
    # dado faltando (prévia sem a linha) → indicadores que dependem dela ficam sem valor.
    dep = (x["grupo"] == "DEP") if "grupo" in x else pd.Series(False, index=x.index)
    subv_cx = g("SubvCusteio").fillna(Subv)
    subv_cx = subv_cx.where(dep, subv_cx.fillna(0))
    Subv = Subv.where(dep, Subv.fillna(0))
    comp = pd.concat([g("DivUniao"), g("SubvCusteio").fillna(g("Subv")), g("Aportes")], axis=1)
    o["fluxo_fiscal"] = ((-g("DivUniao").fillna(0) - subv_cx - g("Aportes").fillna(0)) / 1000
                         ).where(comp.notna().any(axis=1))
    o["transf_receita"] = div(Subv, RL + Subv, (RL + Subv) > 0)
    custos = (RL - LARF) + (-ResFin).clip(lower=0).fillna(0)
    proprias = RL + ResFin.clip(lower=0).fillna(0)
    o["teste_50"] = div(custos, proprias, proprias > 0)
    o["suficiencia_caixa"] = (g("FCO") + subv_cx) / 1000
    o["aportes"] = g("Aportes") / 1000
    ap = pd.concat([g("Aportes"), g("Aportes_a1"), g("Aportes_a2")], axis=1)
    o["aportes_recorrencia"] = (ap > 0).sum(axis=1).where(ap.notna().all(axis=1))
    div3 = -(g("Dividendos").fillna(0) + g("Dividendos_a1").fillna(0) + g("Dividendos_a2").fillna(0))
    lle3 = LLE + g("LLE_a1") + g("LLE_a2")
    o["payout_3a"] = div(div3, lle3, lle3 > 0)
    # B. Rentabilidade
    o["margem_op"] = div(LARF, RL, rl_pos)
    o["dep_res_fin"] = div(g("RF"), RL, rl_pos)
    pl_ini = g("PL_ini").fillna(PL)
    o["roe"] = div(LLE, (PL + pl_ini) / 2, (PL > 0) & (pl_ini > 0))
    o["margem_liq"] = div(LLE, RL, rl_pos)
    o["margem_bruta"] = div(g("LB"), RL, rl_pos)
    # C. Liquidez
    o["liq_corrente"] = div(AC, PC, PC > 0)
    o["liq_seca"] = div(AC - g("Estoques").fillna(0), PC, PC > 0)
    caixa = g("Disp").fillna(g("CaixaFim"))
    consumo = -(g("FCO") + g("Capex").fillna(0))
    o["folego_caixa"] = div(caixa * 12, consumo, consumo > 0)
    o["prazo_fornec"] = div(g("Fornec") * 365, RL - LARF, (RL - LARF) > 0)
    o["prazo_receb"] = div(g("Clientes") * 365, RL, rl_pos)
    # D. Solvência
    o["pt_at"] = div(PT, AT, AT > 0)
    ebitda = LARF + DA.fillna(0)
    o["passivo_ebitda"] = div(PT, ebitda, ebitda > 0)
    o["ebitda_negativo"] = (ebitda <= 0).where(ebitda.notna())
    lucros_ret = g("ResLucros").fillna(0) + g("LucrosAcum").fillna(0)
    o["zscore"] = (6.56 * (AC - PC) / AT + 3.26 * lucros_ret / AT + 6.72 * LARF / AT
                   + 1.05 * div(PL, PT, PT > 0)).where(AT > 0)
    o["cobertura_juros"] = div(LARF, -g("DF"), g("DF") < 0)
    o["divida_at"] = div(g("Divida"), AT, AT > 0)
    # E. Pessoal, eficiência, investimento
    o["pessoal_va"] = div(g("VA_Pessoal"), g("VA"), g("VA") > 0)
    o["reinvestimento"] = div(-g("Capex"), DA, DA > 0)
    o["impostos"] = g("VA_Impostos") / 1000
    o["pessoal_per_capita"] = div(g("VA_Pessoal"), g("Empregados"), g("Empregados") > 0)
    o["receita_por_empregado"] = div(RL, g("Empregados"), g("Empregados") > 0)
    # F. Bancos
    o["pl_at"] = div(PL, AT, AT > 0)
    o["basileia"] = g("Basileia")
    return o


# código: (nome, bloco, núcleo, unidade, grupos, fórmula, referência, limiares FMI, sentido, calibrar BR)
# sentido +1 = maior é melhor; limiares (t1, t2, t3, t4): cat. 1 se passa nos quatro, 5 se não passa em nenhum
INDICADORES = {
    "fluxo_fiscal": ("Fluxo fiscal líquido com a União", "A. Tesouro", True, "R$ mi", "DEP ND BAN",
                     "dividendos e JCP à União − subvenção (caixa) − aportes, 12 meses", "SEST (retorno do Estado como investidor)", None, 1, False),
    "transf_receita": ("Transferências / receita total", "A. Tesouro", True, "×", "DEP",
                       "subvenção ÷ (receita líquida + subvenção)", "FMI-HCT", (0.3, 0.4, 0.5, 0.6), -1, False),
    "teste_50": ("Teste dos 50% (custos ÷ receitas próprias)", "A. Tesouro", True, "×", "DEP ND",
                 "(custos e despesas operacionais + resultado financeiro negativo) ÷ (receita líquida + resultado financeiro positivo)",
                 "FMI-HCT; GFSM 2014 (≥ 2 = produtor não-mercado)", (0.7, 1.0, 1.5, 2.0), -1, False),
    "suficiencia_caixa": ("Suficiência de caixa (FCO + subvenção)", "A. Tesouro", True, "R$ mi", "DEP",
                          "FCO (critério SEST) + subvenção para custeio, 12 meses", "RAF 114 (Tab. 6)", None, 1, False),
    "aportes": ("Aportes da União (12 meses)", "A. Tesouro", True, "R$ mi", "DEP ND BAN",
                "AFAC + aporte + integralização de capital recebidos", "RAF 11, RAF 114, SEST, STN, PLDO, TCU", None, -1, False),
    "aportes_recorrencia": ("Anos com aporte nos últimos 3", "A. Tesouro", True, "anos", "ND BAN",
                            "nº de janelas de 12 meses com aporte > 0 (atual e dois anos anteriores)", "RAF 114 (Tab. 7)", None, -1, False),
    "payout_3a": ("Payout (3 anos)", "A. Tesouro", True, "×", "ND BAN",
                  "dividendos e JCP pagos ÷ lucro líquido, somas de 3 anos", "OCDE (dividendos, 2024); PLDO 2027 (faixas 25%/50%)", None, 1, False),
    "margem_op": ("Margem operacional", "B. Rentabilidade", True, "×", "ND",
                  "LARF ÷ receita líquida (sem subvenção)", "RAF 114 (Tab. 9); FMI-HCT (recuperação de custos 1,5/1,3/1,0/0,8)",
                  (0.33, 0.23, 0.0, -0.25), 1, True),
    "dep_res_fin": ("Receita financeira / receita líquida", "B. Rentabilidade", True, "×", "ND",
                    "receita financeira ÷ receita líquida (alerta: LARF < 0 e lucro > 0)", "RAF 114 (Tab. 10); TCU", None, -1, False),
    "roe": ("ROE", "B. Rentabilidade", True, "×", "ND BAN",
            "lucro líquido 12 meses ÷ PL médio", "FMI-HCT; OCDE; RAF 11", (0.20, 0.10, 0.0, -0.10), 1, True),
    "liq_corrente": ("Liquidez corrente", "C. Liquidez", True, "×", "ND",
                     "ativo circulante ÷ passivo circulante", "FMI-HCT", (2.0, 1.5, 1.3, 1.0), 1, True),
    "folego_caixa": ("Fôlego de caixa", "C. Liquidez", True, "meses", "ND",
                     "caixa ÷ consumo de caixa (FCO + capex, quando negativo) × 12", "PLDO 2027; TCU; Banco Mundial", None, 1, False),
    "prazo_fornec": ("Prazo de pagamento a fornecedores", "C. Liquidez", True, "dias", "DEP ND",
                     "fornecedores × 365 ÷ custos e despesas operacionais (receita líquida − LARF)", "FMI-HCT; RAF 114",
                     (30, 60, 90, 120), -1, True),
    "pt_at": ("Passivo / ativo", "D. Solvência", True, "×", "DEP ND",
              "(passivo circulante + não circulante) ÷ ativo total; > 1 = PL negativo", "FMI-HCT; OCDE; RAF 114 (Tab. 4)",
              (0.3, 0.5, 0.8, 1.0), -1, True),
    "passivo_ebitda": ("Passivo / EBITDA", "D. Solvência", True, "×", "ND",
                       "passivo exigível ÷ (LARF + depreciação e amortização); EBITDA ≤ 0 = cat. 5", "FMI-HCT; Banco Mundial",
                       (1.5, 2.0, 3.0, 5.0), -1, True),
    "zscore": ("Z-score (Altman, emergentes)", "D. Solvência", True, "pontos", "ND",
               "6,56·(AC−PC)/AT + 3,26·(reservas de lucros + lucros acumulados)/AT + 6,72·LARF/AT + 1,05·PL/PT",
               "FMI-HCT (< 1,1 alto risco; > 2,6 baixo)", (2.6, 2.6, 1.1, 1.1), 1, False),
    "basileia": ("Índice de Basileia", "F. Bancos", True, "%", "BAN",
                 "patrimônio de referência ÷ ativos ponderados pelo risco (SIEST)", "STN (RRFU 2025); PLDO 2027", None, 1, False),
    "margem_liq": ("Margem líquida", "B. Rentabilidade", False, "×", "ND", "lucro líquido ÷ receita líquida", "série atual", None, 1, False),
    "margem_bruta": ("Margem bruta", "B. Rentabilidade", False, "×", "ND", "resultado bruto ÷ receita líquida", "TCU", None, 1, False),
    "cobertura_juros": ("Cobertura de juros", "D. Solvência", False, "×", "ND", "LARF ÷ despesa financeira",
                        "FMI-HCT", (2.0, 1.5, 1.2, 1.0), 1, True),
    "liq_seca": ("Liquidez seca", "C. Liquidez", False, "×", "ND", "(AC − estoques) ÷ PC", "FMI-HCT", (1.2, 1.0, 0.8, 0.7), 1, True),
    "prazo_receb": ("Prazo de recebimento", "C. Liquidez", False, "dias", "ND", "clientes × 365 ÷ receita líquida",
                    "FMI-HCT", (30, 40, 50, 75), -1, True),
    "divida_at": ("Dívida financeira / ativo", "D. Solvência", False, "×", "ND",
                  "empréstimos, financiamentos, arrendamentos e debêntures ÷ ativo", "OCDE 2026", None, -1, False),
    "pessoal_va": ("Pessoal / valor adicionado", "E. Pessoal e investimento", False, "×", "DEP ND BAN",
                   "DVA pessoal ÷ valor adicionado a distribuir", "FMI-HT; RAF 114; TCU", None, -1, False),
    "pessoal_per_capita": ("Gasto com pessoal por empregado", "E. Pessoal e investimento", False, "R$ mil", "DEP ND BAN",
                           "DVA pessoal ÷ empregados em dezembro (só fim de ano)", "RAF 114 (Tab. 3)", None, -1, False),
    "receita_por_empregado": ("Receita por empregado", "E. Pessoal e investimento", False, "R$ mil", "ND",
                              "receita líquida ÷ empregados em dezembro (só fim de ano)", "FMI-HT; FMI Quirguistão", None, 1, False),
    "reinvestimento": ("Reinvestimento", "E. Pessoal e investimento", False, "×", "ND",
                       "capex ÷ depreciação e amortização", "OCDE 2026; TCU", None, 1, False),
    "impostos": ("Impostos, taxas e contribuições (DVA)", "A. Tesouro", False, "R$ mi", "DEP ND BAN",
                 "DVA — impostos, taxas e contribuições, 12 meses", "FMI-HT (fluxo fiscal amplo); SEST", None, 1, False),
    "pl_at": ("PL / ativo", "F. Bancos", False, "×", "BAN", "patrimônio líquido ÷ ativo total", "OCDE", None, 1, False),
}


# Classificados, mas fora da nota geral: só existem desde 2025 (plano de 9 dígitos) e
# quebrariam a comparação da nota no tempo
FORA_DA_NOTA = {"prazo_fornec"}


def categoria(v: pd.Series, lim, sentido: int) -> pd.Series:
    falhas = sum(((v < t) if sentido > 0 else (v > t)).astype(int) for t in lim)
    return (1 + falhas).where(v.notna()).astype("Int64")


def limiares_br(bench: pd.DataFrame) -> pd.DataFrame:
    """Limiares BR = posição entre as companhias abertas não financeiras (CVM, DFP).
    Estende o critério do FMI no Quirguistão (cat. 1 = percentil 90, cat. 2 = mediana)
    aos limites de baixo: cat. 3 = entre o 1º quartil e a mediana, cat. 4 = entre o
    percentil 10 e o 1º quartil, cat. 5 = 10% piores. Indicadores sem paralelo no
    mercado (transferências, teste dos 50%) e o Z-score (limites próprios) ficam no FMI."""
    linhas = []
    for cod, (nome, *_r, lim, sentido, calibrar) in INDICADORES.items():
        if not lim:
            continue
        v = bench[cod].astype(float) if cod in bench else pd.Series(dtype=float)
        if cod == "passivo_ebitda" and "ebitda_negativo" in bench:   # EBITDA ≤ 0 = pior posição
            v = v.where(bench.ebitda_negativo != True, np.inf)  # noqa: E712
        v = v.dropna()
        qs = (0.9, 0.5, 0.25, 0.1) if sentido > 0 else (0.1, 0.5, 0.75, 0.9)
        pct = [v.quantile(q, interpolation="nearest") if len(v) else np.nan for q in qs]
        ok = bool(calibrar and len(v) >= 50)
        br = pct if ok else list(lim)
        linhas.append({"indicador": cod, "nome": nome, "sentido": "maior é melhor" if sentido > 0 else "menor é melhor",
                       **{f"fmi_t{i + 1}": t for i, t in enumerate(lim)}, **{f"br_t{i + 1}": t for i, t in enumerate(br)},
                       **{f"cvm_p{int(q * 100)}": p for q, p in zip(qs, pct)}, "cvm_n": len(v), "calibrado": ok})
    return pd.DataFrame(linhas)


def benchmark() -> pd.DataFrame:
    if not ARQ_BENCH.exists():
        log(f"  (sem {ARQ_BENCH.name}: rode benchmark_cvm.py; limiares BR = FMI)")
        return pd.DataFrame()
    b = pd.read_csv(ARQ_BENCH, sep=";")
    w = b.pivot_table(index=["cnpj", "ano"], columns="conta", values="valor_mil", aggfunc="first")
    w = w[(w.get("RL", 0) > 0) & (w.get("AT", 0) >= 100_000)]   # receita positiva e ativo ≥ R$ 100 mi
    log(f"  base CVM: {len(w)} companhia-anos, {w.index.get_level_values(0).nunique()} companhias")
    return calcular(w)


# ─── Pessoal ────────────────────────────────────────────────────────────────
def empregados() -> pd.Series:
    q = pd.read_excel(ARQ_PESSOAL)
    q["ano"] = q["Exercício"].astype(str).str[:4].astype(int)
    q["empresa"] = q.Empresa.map(canon)
    s = q.groupby(["empresa", "ano"])["Qtd Pessoal"].sum()
    # grupos: soma das empresas do grupo econômico
    grp = q[q.Grupo.astype(str).str.upper().str.startswith("GRUPO")].copy()
    grp["empresa"] = grp.Grupo.map(canon)
    s = pd.concat([s, grp.groupby(["empresa", "ano"])["Qtd Pessoal"].sum()])
    return s[~s.index.duplicated(keep="last")].rename("Empregados")


# ─── Saída ──────────────────────────────────────────────────────────────────
def grupo_analise(emp: str, dep: str | None) -> str:
    return "BAN" if emp in BANCOS else "DEP" if str(dep).startswith("Dependente") else "ND"


def alertas(x: pd.DataFrame, o: pd.DataFrame, grupo: pd.Series) -> pd.Series:
    """Sinais objetivos, cada um só no grupo em que faz sentido."""
    nd, dep, ban = grupo == "ND", grupo == "DEP", grupo == "BAN"
    minimo = x.index.get_level_values(0).map(BASILEIA_MIN).fillna(10.5).to_numpy()
    regras = [
        (~ban & (x.PL < 0), "PL negativo"),
        (nd & (x.LARF < 0) & (x.LLE > 0), "lucro só com resultado financeiro"),
        (nd & (o.ebitda_negativo == True), "EBITDA negativo"),  # noqa: E712
        (nd & (o.folego_caixa < 12), "caixa para menos de 12 meses de consumo"),
        ((nd | ban) & (o.aportes_recorrencia >= 2), "aportes em 2 dos últimos 3 anos"),
        (dep & (o.suficiencia_caixa < 0), "subvenção não cobre o caixa operacional"),
        (dep & (o.teste_50 >= 2), "receita própria cobre menos de 50% dos custos"),
        (ban & (o.basileia < minimo + 1), "Basileia a menos de 1 p.p. do mínimo"),
    ]
    a = pd.Series("", index=o.index)
    for cond, texto in regras:
        a += np.where(cond.fillna(False), texto + "; ", "")
    return a.str.rstrip("; ")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--saida", type=Path, default=DATA)
    a = ap.parse_args()

    w, cad = montar_base()
    emp = empregados()
    w["Empregados"] = [emp.get((e, an)) if t == 4 else np.nan for e, an, t in w.index]
    x = doze_meses(w)
    cad = cad.set_index(["empresa", "ano"])
    ult = cad.groupby(level=0).tail(1).reset_index("ano", drop=True)
    meta = pd.DataFrame(index=x.index)
    k = list(zip(x.index.get_level_values(0), x.index.get_level_values(1)))
    meta["dependencia"] = [cad.dependencia.get(i, ult.dependencia.get(i[0])) for i in k]
    meta["setor"] = [cad.setor.get(i, ult.setor.get(i[0])) for i in k]
    meta.loc[meta.index.get_level_values(0).isin(BANCOS), "dependencia"] = "Não dependente"
    meta["grupo"] = [grupo_analise(e, d) for e, d in zip(meta.index.get_level_values(0), meta.dependencia)]
    x["grupo"] = meta.grupo
    o = calcular(x)
    meta["periodo"] = [f"{t}T{an}" for _, an, t in x.index]
    meta["fonte"] = x.fonte
    meta["base_12m"] = x.base_12m
    meta["obs"] = x.obs.str.rstrip("; ")
    meta["alertas"] = alertas(x, o, meta.grupo)

    log("Limiares...")
    lim = limiares_br(benchmark())
    lim_i = lim.set_index("indicador")

    longo = []
    for cod, (nome, bloco, nucleo, unid, grupos, *_r) in INDICADORES.items():
        v = o[cod]
        ok = meta.grupo.isin(grupos.split()) & v.notna()
        if cod == "passivo_ebitda":   # EBITDA ≤ 0: sem valor, mas risco máximo na escala do FMI
            ok |= meta.grupo.isin(grupos.split()) & (o.ebitda_negativo == True)  # noqa: E712
        d = meta[ok].copy()
        d["indicador"], d["nome"], d["bloco"], d["nucleo"], d["unidade"] = cod, nome, bloco, nucleo, unid
        d["valor"] = v[ok]
        if cod in lim_i.index:
            L = lim_i.loc[cod]
            s = 1 if L.sentido == "maior é melhor" else -1
            d["cat_fmi"] = categoria(d.valor, [L.fmi_t1, L.fmi_t2, L.fmi_t3, L.fmi_t4], s)
            d["cat_br"] = categoria(d.valor, [L.br_t1, L.br_t2, L.br_t3, L.br_t4], s)
            if cod == "passivo_ebitda":
                neg = o.ebitda_negativo.reindex(d.index) == True  # noqa: E712
                d.loc[neg, ["cat_fmi", "cat_br"]] = 5
        longo.append(d.reset_index())
    ind = pd.concat(longo, ignore_index=True)
    ind["valor"] = ind.valor.astype(float).round(4)

    # Nota geral = média simples das categorias do núcleo no período; só com 3 ou mais
    # indicadores classificados (bancos: só o ROE tem limiar → sem nota geral)
    nuc = ind[ind.nucleo & ind.cat_fmi.notna() & ~ind.indicador.isin(FORA_DA_NOTA)]
    nota = (nuc.groupby(["empresa", "ano", "tri"])
            .agg(nota_fmi=("cat_fmi", "mean"), nota_br=("cat_br", "mean"), n_indicadores=("cat_fmi", "size"))
            .round(2))
    nota.loc[nota.n_indicadores < 3, ["nota_fmi", "nota_br"]] = np.nan
    painel = (ind[ind.nucleo].pivot_table(index=["empresa", "ano", "tri"], columns="indicador", values="valor", aggfunc="first")
              .join(nota).join(meta[["grupo", "dependencia", "periodo", "fonte", "base_12m", "alertas", "obs"]]))
    cols_ini = ["grupo", "dependencia", "periodo", "fonte", "base_12m", "nota_fmi", "nota_br", "n_indicadores", "alertas"]
    painel = painel[cols_ini + [c for c in INDICADORES if c in painel.columns] + ["obs"]].reset_index()
    # Painel atual: empresas ativas (dado de 2025 em diante), último período com nota
    # (bancos: com ROE); prévia sem contas suficientes não substitui o SIEST
    atual = painel[(painel.ano >= 2025) & (painel.nota_fmi.notna() | ((painel.grupo == "BAN") & painel.roe.notna()))]
    ultimo = (atual.sort_values(["ano", "tri"]).groupby("empresa").tail(1)
              .sort_values(["grupo", "nota_fmi"], ascending=[True, False]))
    mapa = nota.reset_index()
    mapa = mapa[mapa.ano >= 2016].pivot_table(index="empresa", columns=["ano", "tri"], values="nota_fmi")
    mapa.columns = [f"{t}T{an}" for an, t in mapa.columns]

    # Fluxo fiscal agregado (anual), para conferir com a SEST
    fa = x[x.index.get_level_values("tri") == 4]
    agg = pd.DataFrame({
        "dividendos_uniao": -fa.DivUniao.groupby(level="ano").sum(min_count=1) / 1e6,
        "subvencao": fa.SubvCusteio.fillna(fa.Subv).groupby(level="ano").sum(min_count=1) / 1e6,
        "aportes": fa.Aportes.groupby(level="ano").sum(min_count=1) / 1e6,
    }).loc[2016:]
    agg["fluxo_fiscal_liquido"] = agg.dividendos_uniao - agg.subvencao - agg.aportes
    agg = agg.round(2).reset_index().rename(columns={"index": "ano"})

    # Contas: valor publicado (acumulado no ano) e em 12 meses, lado a lado
    cs = [c for c in w.columns if c in SIEST9 or c in ("Basileia", "Empregados", "PT")]
    pub = w[cs].stack().rename("valor_publicado")
    m12 = x[cs].stack().rename("valor_12m")
    contas = pd.concat([pub, m12], axis=1).reset_index().rename(columns={"level_3": "conta"})
    contas.loc[~contas.conta.isin(FLUXOS), "valor_12m"] = np.nan
    contas = contas.merge(meta[["grupo", "periodo", "fonte", "base_12m", "obs"]].reset_index(), on=["empresa", "ano", "tri"])
    dic = pd.DataFrame([{"indicador": c, "nome": n, "bloco": b, "nucleo": nu, "unidade": u, "grupos": g, "formula": f,
                         "referencia": r} for c, (n, b, nu, u, g, f, r, *_x) in INDICADORES.items()])
    notas = pd.DataFrame({"nota": [
        "Valores em R$ mil (contas) e R$ mi (indicadores monetários). Fluxos em 12 meses (coluna base_12m).",
        "Fonte por período: SIEST anual (2008–2024), SIEST trimestral (2025), informe da empresa (prévia, só sem SIEST).",
        "LARF, resultado financeiro e subvenção separados só desde 2016 (plano de 6 dígitos); dividendos à União desde 2020.",
        "Dividendos à União estimados pela participação média da União quando o dado não separa (coluna obs).",
        "Fornecedores e clientes só no plano de 9 dígitos (2025+): prazos começam em 2025.",
        "Categorias: 1 = risco baixo ... 5 = risco alto. cat_fmi = limiares indicativos do FMI (HCT 2021);"
        " cat_br = posição entre as companhias abertas não financeiras (CVM, DFP 2023–2025): 1 = 10% melhores,"
        " 2 = acima da mediana, 3 = entre o 1º quartil e a mediana, 4 = entre o percentil 10 e o 1º quartil, 5 = 10% piores.",
        "Z-score: lucros retidos = reservas de lucros + lucros/prejuízos acumulados (Lei 11.638/2007). Só não dependentes.",
        "Bancos (BAN): ROE, PL/ativo, payout, fluxo fiscal e Basileia (SIEST; mínimo com adicionais 10,5%, BB e Caixa 11,5%).",
        "BB e BNDES sem prévia de 2026: as fontes disponíveis estão em IFRS e o SIEST usa BR GAAP.",
        "Nota geral = média simples das categorias do núcleo disponíveis no período (n_indicadores ≥ 3), sem o prazo de"
        " fornecedores (só existe desde 2025). Bancos: sem nota geral (só o ROE tem limiar).",
        "Passivo/EBITDA na escala BR: mais de 10% das companhias abertas têm EBITDA ≤ 0; esses casos são cat. 5 (limite br_t4 = inf).",
        "Prévia dos informes: contas fora do padrão da própria empresa no SIEST são descartadas (coluna obs).",
    ]})

    a.saida.mkdir(parents=True, exist_ok=True)
    tag = f"{date.today():%Y%m%d}"
    arq = a.saida / f"indicadores_estatais_{tag}.xlsx"
    log(f"Gravando {arq}...")
    with pd.ExcelWriter(arq, engine="openpyxl") as wr:
        ultimo.to_excel(wr, sheet_name="Painel_ultimo", index=False)
        mapa.reset_index().to_excel(wr, sheet_name="Mapa_nota_FMI", index=False)
        painel.to_excel(wr, sheet_name="Painel_serie", index=False)
        ind.to_excel(wr, sheet_name="Indicadores", index=False)
        agg.to_excel(wr, sheet_name="Fluxo_fiscal_agregado", index=False)
        lim.to_excel(wr, sheet_name="Limiares", index=False)
        dic.to_excel(wr, sheet_name="Dicionario", index=False)
        notas.to_excel(wr, sheet_name="Notas", index=False)
        for ws in wr.sheets.values():
            ws.freeze_panes = "B2"
            for col in ws.columns:
                ws.column_dimensions[col[0].column_letter].width = min(max(len(str(c.value or "")) for c in col[:200]) + 2, 45)
    ind.to_csv(a.saida / f"indicadores_estatais_{tag}.csv", sep=";", index=False, encoding="utf-8-sig")
    contas.to_csv(a.saida / f"contas_estatais_{tag}.csv", sep=";", index=False, encoding="utf-8-sig")
    log(f"fim: {ind.empresa.nunique()} empresas, {ind.periodo.nunique()} períodos, {len(ind)} valores")


if __name__ == "__main__":
    main()
