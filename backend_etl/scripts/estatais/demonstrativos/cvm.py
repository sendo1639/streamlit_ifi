"""
Contas-chave a partir dos CSVs da CVM (ITR/DFP) baixados pelo coletor
=====================================================================
Mesmo formato de saída do mapear.py (conta, valor_mil, linha, regra), com as
contas de CONTAS. Vale para o leiaute padrão (Petrobras, Telebras) e o de
instituições financeiras (BB, BNB, BASA). As contas são achadas pelo nome
(DS_CONTA) dentro do demonstrativo e do nível do código, porque os códigos
mudam entre leiautes (PL = 2.03 nas não financeiras, 2.07 nos bancos).

Convenções do SIEST aplicadas: passivo exigível = passivo total − PL; fluxos
acumulados no ano (DT_INI_EXERC = 1º de janeiro); grupo = consolidado.
"""
from __future__ import annotations

import re
import unicodedata
import warnings
from pathlib import Path

import pandas as pd

warnings.filterwarnings("ignore", "This pattern is interpreted as a regular expression")

# Empresas cuja série no SIEST é a individual (as demais usam o consolidado, se houver)
INDIVIDUAL = {"TELEBRAS", "BNB", "BASA"}


def _sa(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", s).strip()


def carregar(fonte: str | Path | pd.DataFrame, empresa: str = "", ordem: str = "ÚLTIMO") -> pd.DataFrame:
    """Linhas do período de referência (ÚLTIMO; PENÚLTIMO = ano anterior), na visão do
    SIEST, acumuladas no ano. `fonte`: CSV do coletor ou DataFrame com as mesmas colunas."""
    d = fonte if isinstance(fonte, pd.DataFrame) else pd.read_csv(fonte, sep=";", dtype=str, encoding="utf-8-sig")
    d = d[d.ORDEM_EXERC == ordem].copy()
    vis = "individual" if empresa.upper() in INDIVIDUAL or "consolidado" not in set(d.visao) else "consolidado"
    d = d[d.visao == vis]
    # DRE/DFC/DVA de ITR trazem "3 meses" e "acumulado": fica o acumulado (início mais antigo)
    d["ini"] = pd.to_datetime(d.DT_INI_EXERC, errors="coerce")
    ini = d.groupby("demonstrativo")["ini"].transform("min")
    d = d[d.ini.isna() | (d.ini == ini)]
    d["valor_mil"] = pd.to_numeric(d.VL_CONTA, errors="coerce") / d.ESCALA_MOEDA.map({"MIL": 1}).fillna(1000)
    d["nivel"] = d.CD_CONTA.str.count(r"\.") + 1
    d["ds"] = d.DS_CONTA.map(_sa)
    d.attrs["visao"] = vis
    return d.drop_duplicates(["demonstrativo", "CD_CONTA"])


def _achar(d: pd.DataFrame, dem: str, padrao: str, nivel=None, sob: str | None = None,
           qual: str = "primeira", excluir: str | None = None):
    x = d[d.demonstrativo.str.startswith(dem)]
    if sob:
        x = x[x.CD_CONTA.str.startswith(sob + ".")]
    if nivel:
        x = x[x.nivel.isin(nivel if isinstance(nivel, (list, tuple)) else [nivel])]
    x = x[x.ds.str.contains(padrao, regex=True)]
    if excluir:
        x = x[~x.ds.str.contains(excluir, regex=True)]
    x = x[x.valor_mil.notna()]
    if x.empty:
        return None, ""
    if qual == "soma":
        return float(x.valor_mil.sum()), " + ".join(f"{c} {s}" for c, s in zip(x.CD_CONTA, x.DS_CONTA))
    r = x.iloc[0]
    return float(r.valor_mil), f"{r.CD_CONTA} {r.DS_CONTA}"


def mapear_cvm(fonte: str | Path | pd.DataFrame, empresa: str = "", ordem: str = "ÚLTIMO") -> pd.DataFrame:
    d = carregar(fonte, empresa, ordem)
    out: dict[str, tuple[float, str, str]] = {}

    def put(conta, achado, regra="nome"):
        v, linha = achado
        if v is not None and conta not in out:
            out[conta] = (v, linha, regra)

    # Balanço — ativo
    put("AT", _por_codigo(d, "BPA", "1"))
    put("AC", _achar(d, "BPA", r"^ativo circulante", 2))
    put("Disp", _achar(d, "BPA", r"^caixa e equivalentes", [2, 3]))
    put("Clientes", _achar(d, "BPA", r"^contas a receber", 3, sob="1.01"))
    put("Estoques", _achar(d, "BPA", r"^estoques", 3, sob="1.01"))
    put("ANC", _achar(d, "BPA", r"^ativo (nao|realizavel).*circulante|^ativo nao circulante", 2))
    put("Imob", _achar(d, "BPA", r"^imobilizado$", [2, 3]))
    put("Intang", _achar(d, "BPA", r"^intangivel$", [2, 3]))
    # Balanço — passivo e PL
    put("PL", _achar(d, "BPP", r"^patrimonio liquido", 2))
    put("PC", _achar(d, "BPP", r"^passivo circulante", 2))
    put("PNC", _achar(d, "BPP", r"^passivo nao circulante", 2))
    put("Fornec", _achar(d, "BPP", r"^fornecedores", 3, sob="2.01"))
    put("Emprest_c", _achar(d, "BPP", r"^emprestimos e financiamentos", 3, sob="2.01"))
    put("Emprest_nc", _achar(d, "BPP", r"^emprestimos e financiamentos", 3, sob="2.02"))
    pl_cod = _cod_de(d, "BPP", r"^patrimonio liquido", 2)
    if pl_cod:
        put("CapSocial", _achar(d, "BPP", r"^capital social", 3, sob=pl_cod))
        put("ResLucros", _achar(d, "BPP", r"^reservas? de lucros", 3, sob=pl_cod))
        put("LucrosAcum", _achar(d, "BPP", r"^lucros?.*prejuizos? acumulados|^lucros acumulados|^prejuizos acumulados", 3, sob=pl_cod))
    tot, _ = _por_codigo(d, "BPP", "2")
    if "PC" in out and "PNC" in out:
        out["PT"] = (out["PC"][0] + out["PNC"][0], "PC + PNC", "derivada")
    elif tot is not None and "PL" in out:
        out["PT"] = (tot - out["PL"][0], "passivo total − PL", "derivada")
    if "Emprest_c" in out or "Emprest_nc" in out:
        out["Divida"] = (out.get("Emprest_c", (0,))[0] + out.get("Emprest_nc", (0,))[0], "empréstimos CP + LP", "derivada")
    # DRE
    put("RL", _achar(d, "DRE", r"^receita de venda", 2))
    put("CMV", _achar(d, "DRE", r"^custo dos? (bens|produtos|servicos|mercadorias)", 2))
    put("LB", _achar(d, "DRE", r"^resultado bruto$", 2))
    put("LARF", _achar(d, "DRE", r"^resultado antes do resultado financeiro", 2))
    put("ResFin", _achar(d, "DRE", r"^resultado financeiro", 2))
    put("RF", _achar(d, "DRE", r"^receitas financeiras", 3))
    put("DF", _achar(d, "DRE", r"^despesas financeiras", 3))
    put("LAIR", _achar(d, "DRE", r"^resultado antes dos tributos", 2))
    put("IR", _achar(d, "DRE", r"^imposto de renda e contribuicao social", 2))
    put("LLE", _achar(d, "DRE", r"^lucro.*(liquido|consolidado do periodo|do periodo)", 2,
                      excluir=r"operacoes continuadas|antes das participacoes|por acao"))
    # DFC (acumulado no ano)
    put("FCO", _achar(d, "DFC", r"^caixa liquido.*operacion", 2))
    put("FCI", _achar(d, "DFC", r"^caixa liquido.*investimento", 2))
    put("FCF", _achar(d, "DFC", r"^caixa liquido.*financiamento", 2))
    put("DA", _achar(d, "DFC", r"deprecia|amortiza", [3, 4], sob="6.01", qual="soma", excluir=r"arrendamento|direito de uso"))
    put("Capex", _so_negativos(_linhas(d, "DFC", r"(aquisic|adic|investimentos? em|compras? de).*(imobilizado|intangive)|^imobilizado|^intangivel", "6.02")))
    put("Dividendos", _so_negativos(_linhas(d, "DFC", r"dividend|juros sobre (o )?capital", "6.03")))
    put("Aportes", _so_positivos(_linhas(d, "DFC", r"aumento de capital|integralizacao de capital|afac|adiantamento para futuro aumento|aporte", "6.03")))
    put("CaixaFim", _achar(d, "DFC", r"^saldo final de caixa", 3))
    # DVA
    put("VA", _achar(d, "DVA", r"^valor adicionado total a distribuir", 2))
    put("VA_Pessoal", _achar(d, "DVA", r"^pessoal", 3))
    put("VA_Impostos", _achar(d, "DVA", r"^impostos, taxas e contribuicoes", 3))
    put("VA_CapTerc", _achar(d, "DVA", r"^remuneracao de capitais de terceiros", 3))
    put("VA_CapProp", _achar(d, "DVA", r"^remuneracao de capitais proprios", 3))
    # Subvenção do Tesouro: sem linha própria na DRE (fica no resultado operacional);
    # a DVA a mostra nas receitas. Convenção do SIEST (conferida na Telebras 2025):
    # sai do LARF e do FCO e entra no FCF, pelo valor da DRE.
    sv, linha = _achar(d, "DVA", r"subvenc", None, sob="7.01", qual="soma")
    if sv:
        out["Subv"] = (sv, linha, "cvm:DVA")
        for conta, sinal in (("LARF", -1), ("FCO", -1), ("FCF", +1)):
            if conta in out:
                v, l, _ = out[conta]
                out[conta] = (v + sinal * sv, f"{l} {'−' if sinal < 0 else '+'} subvenção", "cvm:subvenção")
    df = pd.DataFrame([{"conta": k, "valor_mil": v, "linha": l, "regra": f"cvm:{r}"} for k, (v, l, r) in out.items()],
                      columns=["conta", "valor_mil", "linha", "regra"])
    df.attrs["visao"] = d.attrs.get("visao")
    return df


def _por_codigo(d, dem, codigo):
    x = d[d.demonstrativo.str.startswith(dem) & (d.CD_CONTA == codigo) & d.valor_mil.notna()]
    return (float(x.valor_mil.iloc[0]), f"{codigo} {x.DS_CONTA.iloc[0]}") if len(x) else (None, "")


def _cod_de(d, dem, padrao, nivel):
    x = d[d.demonstrativo.str.startswith(dem) & (d.nivel == nivel) & d.ds.str.contains(padrao, regex=True)]
    return x.CD_CONTA.iloc[0] if len(x) else None


def _linhas(d, dem, padrao, sob):
    """Linhas-folha (sem filhas com valor) que casam o padrão, sob o código dado."""
    x = d[d.demonstrativo.str.startswith(dem) & d.CD_CONTA.str.startswith(sob + ".") & d.valor_mil.notna()]
    x = x[x.ds.str.contains(padrao, regex=True)]
    folha = [not x.CD_CONTA.str.startswith(c + ".").any() for c in x.CD_CONTA]
    return x.loc[folha]


def _so_negativos(x):
    x = x[x.valor_mil < 0]
    return (float(x.valor_mil.sum()), " + ".join(x.CD_CONTA + " " + x.DS_CONTA)) if len(x) else (None, "")


def _so_positivos(x):
    x = x[x.valor_mil > 0]
    return (float(x.valor_mil.sum()), " + ".join(x.CD_CONTA + " " + x.DS_CONTA)) if len(x) else (None, "")
