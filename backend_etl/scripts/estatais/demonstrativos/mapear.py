"""
Mapeamento: linhas do demonstrativo (leitor.py) → contas-chave no critério do SIEST
===================================================================================
Cada conta-chave tem o código SIEST de 9 dígitos (plano trimestral 2025+) para
validação automática, e regras de nome aplicadas DENTRO da seção certa:
  Balanço  parte ativo/passivo/PL e subseção circulante/não circulante;
  DFC      seção operacional/investimento/financiamento;
  DRE/DVA  ordem das linhas.
Convenções do SIEST aplicadas depois da leitura (empresas dependentes):
  - Subvenção do Tesouro fica FORA da receita líquida, do resultado antes do
    resultado financeiro (LARF) e do caixa operacional (FCO). Se o PDF a põe
    dentro (receita ou lucro que entra na DFC), ela é descontada.
    Conferido: FCO_PDF = FCO_SIEST + subvenção, exato (Embrapa, CPRM, NUCLEP,
    CEITEC, Trensurb, Codevasf 2025).
  - Passivo total (exigível) = circulante + não circulante (o "total do passivo"
    das empresas costuma incluir o PL).
Valores em R$ mil.

Uso:
    from mapear import mapear
    contas = mapear(linhas_do_leitor)        # DataFrame conta, valor_mil, linha, regra
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from leitor import normalizar_rotulo  # noqa: E402

FATOR = {"mil": 1.0, "unidade": 1 / 1000, "milhao": 1000.0}

# conta → (descrição, códigos SIEST somados, sinal no SIEST relativo ao PDF)
CONTAS = {
    # Balanço
    "AT": ("Ativo total", [110000000]),
    "AC": ("Ativo circulante", [110100000]),
    "Disp": ("Caixa e equivalentes (Balanço)", [110101000]),
    "Clientes": ("Clientes / contas a receber (CP)", [110119000]),
    "Estoques": ("Estoques (CP)", [110113000]),
    "ANC": ("Ativo não circulante", [110200000]),
    "Imob": ("Imobilizado", [110207000]),
    "Intang": ("Intangível", [110210000]),
    "PC": ("Passivo circulante", [120100000]),
    "Fornec": ("Fornecedores (CP)", [120104040]),
    "Emprest_c": ("Empréstimos, financiamentos, arrendamentos e debêntures (CP)", [120107000]),
    "PNC": ("Passivo não circulante", [120200000]),
    "Emprest_nc": ("Empréstimos, financiamentos, arrendamentos e debêntures (LP)", [120207000]),
    "PT": ("Passivo exigível total (PC + PNC)", [120000000]),
    "PL": ("Patrimônio líquido", [130000000]),
    "CapSocial": ("Capital social", [130100000]),
    "LucrosAcum": ("Lucros/prejuízos acumulados", [131000000]),
    "Divida": ("Dívida bruta (empréstimos, financiamentos, arrendamentos, debêntures)", [120107000, 120207000]),
    # DRE
    "RB": ("Receita bruta", [220100000]),
    "RL": ("Receita líquida (sem subvenção)", [230000000]),
    "CMV": ("Custo das mercadorias e serviços", [230100000]),
    "LB": ("Resultado bruto", [240000000]),
    "LARF": ("Resultado antes do resultado financeiro (sem subvenção)", [250000000]),
    "ResFin": ("Resultado financeiro", [250100000]),
    # o "receitas financeiras" das empresas inclui as variações monetárias ativas,
    # que o SIEST separa (conferido em 2025: 71 de 96 batem com a soma, 29 sem ela)
    "RF": ("Receita financeira (com variações monetárias ativas)", [250101000, 250107010]),
    "DF": ("Despesa financeira (com variações monetárias passivas)", [250104000, 250107040]),
    "Subv": ("Subvenção do Tesouro Nacional", [260100000]),
    "LAIR": ("Resultado antes dos tributos sobre o lucro", [280000000]),
    "IR": ("IR e CSLL", [280100000]),
    "LLE": ("Lucro/prejuízo líquido", [290000000]),
    # DFC
    "FCO": ("Caixa das atividades operacionais (sem subvenção)", [319900000]),
    "DA": ("Depreciação, amortização e exaustão (DFC)", [310401000]),
    "Capex": ("Aquisição de imobilizado e intangível", [320007000, 320013000]),
    "FCI": ("Caixa das atividades de investimento", [329900000]),
    "Dividendos": ("Dividendos e JCP pagos", [330022000, 330025000]),
    "Aportes": ("AFAC, aporte e integralização de capital recebidos", [330031000, 330034000, 330037000]),
    "FCF": ("Caixa das atividades de financiamento (com subvenção)", [339900000]),
    "CaixaFim": ("Caixa e equivalentes no fim do período (DFC)", [390000000]),
    # DVA
    "VA": ("Valor adicionado a distribuir", [480000000]),
    "VA_Pessoal": ("DVA — pessoal", [490100000]),
    "VA_Impostos": ("DVA — impostos, taxas e contribuições", [490400000]),
    "VA_CapTerc": ("DVA — remuneração de capitais de terceiros", [490700000]),
    "VA_CapProp": ("DVA — remuneração de capitais próprios", [491000000]),
}

# ── Regras de nome ──────────────────────────────────────────────────────────
# (conta, demonstrativo, onde, padrão, qual, excluir)
#   onde: filtro de seção (ver secoes()); qual: 'primeira' | 'ultima' | 'soma'
EXC_TOTAL = r"\bantes\b|por acao|abrangente|atribu|nao afetam|participac"
RX_VA = {
    "VA_Pessoal": r"^(pessoal|remunerac(ao|oes) do trabalho|empregados|salarios e encargos)\b",
    "VA_Impostos": r"^(impostos,? taxas e contribuic|remunerac(ao|oes) do governo|governo|tributos$|tributos,? taxas)",
    "VA_CapTerc": r"remunerac(ao|oes) (de|do|dos) capita(l|is) de terceiros|^(financiadores|terceiros|capita(l|is) de terceiros)\b",
    "VA_CapProp": r"remunerac(ao|oes) (de|do|dos|aos) (capita(l|is) proprios?|acionistas)|^(acionistas|capita(l|is) proprios?)\b",
}
RX_VA_FIM = r"valor adicionado (total )?distribuido|^total do valor distribuido|^total distribuido"
REGRAS = [
    # Balanço — ativo
    # Ativo total = o maior valor entre os candidatos (há "Total" de subgrupo; a
    # linha-título "ATIVO" às vezes já traz o total — EBC)
    ("AT", "Balanço", "ativo", r"^(total (geral )?(do |dos )?ativos?|ativos? total|total( geral)?|ativos?)( total| consolidado)?$", "max", None),
    ("AC", "Balanço", "ativo", r"^(total (do )?)?ativo circulante$|^circulante$", "primeira", None),
    ("Disp", "Balanço", "ativo_c", r"^(caixa e equivalentes?( de caixa)?|disponibilidades|disponivel|caixa e bancos|caixa e aplicacoes)", "primeira", None),
    ("Clientes", "Balanço", "ativo_c", r"^(clientes|contas a receber|creditos? (a receber )?(de|com) clientes|duplicatas a receber|contas a receber de clientes)", "primeira", r"outras|demais"),
    ("Estoques", "Balanço", "ativo_c", r"^estoques?\b", "primeira", None),
    ("ANC", "Balanço", "ativo", r"^(total (do )?)?ativo nao circulante$|^nao circulante$", "primeira", None),
    ("Imob", "Balanço", "ativo_nc", r"^imobilizad[oa]s?( liquido| em operacao)?$|^imobilizado\b", "primeira", r"direito de uso|em andamento"),
    ("Intang", "Balanço", "ativo_nc", r"^intangive(l|is)( liquido)?\b", "primeira", None),
    # Balanço — passivo
    ("PC", "Balanço", "passivo", r"^(total (do )?)?passivo circulante$|^circulante$", "primeira", None),
    ("Fornec", "Balanço", "passivo_c", r"^fornecedores?\b", "primeira", None),
    ("Emprest_c", "Balanço", "passivo_c", r"^(emprestimos|financiamentos|debentures)", "primeira", r"concedid|a receber"),
    ("Arrend_c", "Balanço", "passivo_c", r"^(passivos? de |obrigacoes (por|de) )?arrendamentos?( mercantil| a pagar)?$|^arrendamentos? a pagar", "primeira", None),
    ("PNC", "Balanço", "passivo", r"^(total (do )?)?passivo nao circulante$|^nao circulante$|^exigivel a longo prazo$", "primeira", None),
    ("Emprest_nc", "Balanço", "passivo_nc", r"^(emprestimos|financiamentos|debentures)", "primeira", r"concedid|a receber"),
    ("Arrend_nc", "Balanço", "passivo_nc", r"^(passivos? de |obrigacoes (por|de) )?arrendamentos?( mercantil| a pagar)?$|^arrendamentos? a pagar", "primeira", None),
    ("PL_total", "Balanço", "pl", r"^total (do )?patrimonio liquido|^patrimonio liquido total|^total do pl\b|^patrimonio liquido \(?passivo a descoberto\)?$|^total do passivo a descoberto", "primeira", None),
    ("PL_cab", "Balanço", "pl", r"^(patrimonio liquido|passivo a descoberto)\b", "primeira", r"atribu|controlador"),
    ("CapSocial", "Balanço", "pl", r"^capital (social|subscrito)( realizado| integralizado)?\b", "primeira", r"a integralizar"),
    ("LucrosAcum", "Balanço", "pl", r"^(lucros?|prejuizos?|resultados?)( ou | e | )?(lucros? |prejuizos? )?acumulados?", "primeira", None),
    ("TotPassPL", "Balanço", "todos", r"^(total )?(geral )?(do |dos )?passivos?( e| \+)( do)? (patrimonio liquido|pl)$|^total do passivo e do patrimonio|^passivos? e patrimonio liquido$", "max", None),
    # DRE
    ("RB", "DRE", "todos", r"^receitas? (operacional |operacionais )?brutas?\b", "primeira", None),
    ("RL", "DRE", "todos", r"^(total da )?receitas? (operacional |operacionais )?liquidas?\b|^receita liquida\b", "primeira", None),
    ("CMV", "DRE", "todos", r"^(\(-\) )?custos? (dos|das|de) (servicos|produtos|mercadorias|vendas|bens)|^custo operacional|^custos? dos? servicos? prestados", "primeira", None),
    ("LB", "DRE", "todos", r"^(lucro|resultado|prejuizo)s?( prejuizo| lucro)?( operacional)? brut[oa]", "primeira", None),
    ("LARF", "DRE", "todos", r"antes (do|das) (resultado|receitas e despesas|despesas e receitas) financeir|^(lucro|resultado|prejuizo)s?( prejuizo| lucro)? operaciona(l|is)( liquido)?$", "primeira", r"brut"),
    ("ResFin", "DRE", "todos", r"^(resultado|receitas? e despesas|despesas e receitas) financeir[oa]s?( liquid[oa]s?)?$|^resultado financeiro\b", "primeira", None),
    ("RF", "DRE", "todos", r"^receitas? financeiras?\b", "primeira", None),
    ("DF", "DRE", "todos", r"^despesas? financeiras?\b", "primeira", None),
    ("Subv", "DRE", "todos", r"^(receitas? de )?subvenc(ao|oes)|^repasses? para subvenc|^transferencias? do tesouro|^recursos (recebidos )?do tesouro",
     "primeira", r"\bantes\b|a pagar|a receber|a realizar|nao monetari|investimento"),
    ("LAIR", "DRE", "todos", r"antes (do|dos|da) (imposto|tributos|ir\b|irpj|provisao para (o )?imposto|contribuicao social)", "primeira", r"financeir"),
    ("LLE", "DRE", "todos", r"(lucro|resultado|prejuizo).*(liquido|do periodo|do exercicio|do trimestre)", "ultima", EXC_TOTAL),
    # DFC
    ("FCO_pdf", "DFC", "oper", r"(caixa|recursos).*(atividades operacionais|operacoes|operacional)|fluxo de caixa.*atividades operacionais|atividades operacionais", "ultima",
     r"^atividades operacionais$|^fluxos? de caixa (das|de) atividades operacionais$|antes|ajust|variac"),
    ("DA", "DFC", "oper", r"^deprecia|^amortiza|exaust", "primeira", r"acumulad|ajuste"),
    ("Capex", "DFC", "inv", r"aquisic(ao|oes)|^(aumento|adicoes?|compras?|investimentos?) (do |ao |de |em |no )?(ativo )?(imobilizado|intangivel)|^imobilizado|^intangivel", "soma",
     r"investimentos? em (controlad|coligad|participac)|titulos|aplicac|valores mobiliarios|alienac|venda"),
    ("FCI", "DFC", "inv", r"(caixa|recursos).*atividades de investimento|atividades de investimento", "ultima", r"^atividades de investimentos?$|^fluxos? de caixa (das|de) atividades de investimentos?$"),
    ("Dividendos", "DFC", "fin", r"dividendos|juros sobre (o )?capital proprio|\bjcp\b", "soma", r"recebid"),
    ("Aportes", "DFC", "fin", r"\bafac\b|adiantamentos? para futuro aumento de capital|aumento de capital|aporte|integralizac|recursos recebidos para aumento", "soma", None),
    ("Subv_fin", "DFC", "fin", r"subvenc|recursos recebidos do tesouro|transferencias? (financeiras? )?(recebidas? )?do tesouro|repasses? (recebidos )?(do tesouro|para custeio)", "soma", None),
    ("FCF", "DFC", "fin", r"(caixa|recursos).*atividades de financiamento|atividades de financiamento", "ultima", r"^atividades de financiamentos?$|^fluxos? de caixa (das|de) atividades de financiamentos?$"),
    ("CaixaFim", "DFC", "fim", r"(no )?(fim|final) do (periodo|exercicio|trimestre|semestre)|saldo final|caixa e equivalentes de caixa no (fim|final)", "primeira", r"inicio|inicial"),
    # DVA
    ("VA", "DVA", "todos", r"valor adicionado (total )?(liquido )?a distribuir", "primeira", None),
    # grupos da distribuição: título sem valor → soma dos itens (ver _valor_grupo)
    ("VA_Pessoal", "DVA", "dist", RX_VA["VA_Pessoal"], "grupo", None),
    ("VA_Impostos", "DVA", "dist", RX_VA["VA_Impostos"], "grupo", r"exceto|federais irpj"),
    ("VA_CapTerc", "DVA", "dist", RX_VA["VA_CapTerc"], "grupo", r"e proprios"),
    ("VA_CapProp", "DVA", "dist", RX_VA["VA_CapProp"], "grupo", None),
]

# Linhas que abrem/fecham seções ("total do ativo circulante" NÃO fecha o ativo)
RX_ATIVO_FIM = re.compile(r"^(total (geral )?(do |dos )?ativos?|ativos? total)( total| consolidado)?$")
RX_TOTAL_SO = re.compile(r"^total( geral)?$")
# "Receitas financeiras Nota a", "Circulante nota 5": a referência à nota sai do nome
RX_NOTA_FIM = re.compile(r"\s+(nota|notas|ne|nota explicativa)(\s+[\w.]{1,5})*$")
RX_PASSIVO_INI = re.compile(r"^passivos?( e patrimonio liquido| e pl)?$|^passivo circulante$|^(total (do )?)?passivo circulante$")
RX_NC = re.compile(r"nao circulante|realizavel a longo prazo|exigivel a longo prazo")
RX_CIRC = re.compile(r"^(total (do )?)?(ativo |passivo )?circulante$")
RX_PL = re.compile(r"^(total (do )?)?patrimonio liquido|^passivo a descoberto")
RX_INV = re.compile(r"atividades de investimento")
RX_FIN = re.compile(r"atividades de financiamento")
RX_FIM = re.compile(r"(aumento|reducao|variacao|acrescimo|decrescimo).*(caixa|disponibilidades)|caixa e equivalentes de caixa no (inicio|fim|final)|saldo (inicial|final)")
RX_DIST = re.compile(r"distribuic(ao|oes) do valor adicionado")
RX_VA_DISTRIBUIR = re.compile(r"valor adicionado (total )?(liquido )?a distribuir")
RX_IR = r"imposto de renda|contribuic(ao|oes) social|\birpj\b|\bcsll\b|(tributos|impostos) sobre (o )?lucro|\bir\b.*\bcs\b"
RX_IR_TOTAL = r"(imposto de renda|\bir\b|\birpj\b).*(contribuic|\bcs\b|\bcsll\b)|(tributos|impostos) sobre (o )?lucro"


def secoes(d: pd.DataFrame) -> pd.DataFrame:
    """Marca em cada linha: parte (ativo/passivo/pl), sub (c/nc) no Balanço; sec
    (oper/inv/fin/fim) na DFC; dist (bool) na DVA. 'ordem' = posição na leitura."""
    d = d.copy()
    d["rot"] = d["rubrica_nome"].map(normalizar_rotulo).str.replace(RX_NOTA_FIM, "", regex=True)
    d["ordem"] = range(len(d))
    parte, sub, sec, dist = [], [], [], []
    for dem, g in d.groupby("demonstrativo", sort=False):
        p, s, se, di = "ativo", "c", "oper", False
        maior_ativo = 0.0
        for r in g.itertuples():
            rot = r.rot
            junto = rot.replace(" ", "")          # palavras partidas: "n ao circulante"
            fecha_ativo = False
            if dem == "Balanço":
                lado = getattr(r, "lado", None)
                if lado == "Ativo" and p != "ativo":
                    p, s = "ativo", "c"
                elif lado == "Passivo" and p == "ativo":
                    p, s = "passivo", "c"
                if p == "ativo" and RX_PASSIVO_INI.search(rot) and lado != "Ativo":
                    p, s = "passivo", "c"
                if p != "pl" and RX_PL.search(rot) and p == "passivo":
                    p = "pl"
                if "naocirculante" in junto or RX_NC.search(rot):
                    s = "nc"
                elif RX_CIRC.search(rot) or junto in ("circulante", "ativocirculante", "passivocirculante"):
                    s = "c"
                v = abs(r.valor) if pd.notna(r.valor) else 0.0
                if p == "ativo":
                    # "Total" sozinho só fecha o ativo se for o maior valor visto até ali
                    fecha_ativo = bool(RX_ATIVO_FIM.search(rot)) or (bool(RX_TOTAL_SO.search(rot)) and v >= maior_ativo > 0)
                    maior_ativo = max(maior_ativo, v)
            elif dem == "DFC":
                if RX_INV.search(rot) and se == "oper" and not re.search(r"operac", rot):
                    se = "inv"
                elif RX_FIN.search(rot) and se in ("oper", "inv"):
                    se = "fin"
                elif RX_FIM.search(rot) and se in ("inv", "fin"):
                    se = "fim"
            elif dem == "DVA" and RX_DIST.search(rot):
                di = True
            parte.append(p)
            sub.append(s)
            sec.append(se)
            dist.append(di)
            # sem título "Distribuição": ela começa depois do "valor adicionado a distribuir"
            if dem == "DVA" and RX_VA_DISTRIBUIR.search(rot):
                di = True
            if fecha_ativo and getattr(r, "lado", None) != "Ativo":
                p, s = "passivo", "c"          # depois do total do ativo vem o passivo
    d["parte"], d["sub"], d["sec"], d["dist"] = parte, sub, sec, dist
    return d


def _valor_grupo(d: pd.DataFrame, h: pd.Series, parar: str) -> tuple[float | None, str]:
    """Título de grupo sem valor ("Pessoal" seguido de Remuneração direta, Benefícios,
    FGTS): soma os itens até o próximo título/grupo; um subtotal sem nome logo
    depois dos itens (Trensurb) é o valor do grupo."""
    g = d[(d["demonstrativo"] == h["demonstrativo"]) & (d["ordem"] > h["ordem"])]
    itens = []
    for r in g.itertuples():
        if re.search(parar, r.rot) or (pd.isna(r.valor) and r.rot):
            break
        if pd.isna(r.valor):
            continue
        if not r.rot:                       # subtotal sem nome
            return r.valor_mil, "subtotal sem nome"
        itens.append(r.valor_mil)
    return (sum(itens), f"soma de {len(itens)} itens") if itens else (None, "")


def _filtro(d: pd.DataFrame, dem: str, onde: str, com_titulos: bool = False) -> pd.DataFrame:
    x = d[d["demonstrativo"] == dem]
    if not com_titulos:
        x = x[x["valor"].notna()]
    if onde in ("ativo", "passivo", "pl"):
        return x[x["parte"] == onde]
    if onde in ("ativo_c", "ativo_nc", "passivo_c", "passivo_nc"):
        p, s = onde.split("_")
        return x[(x["parte"] == p) & (x["sub"] == s)]
    if onde in ("oper", "inv", "fin", "fim"):
        return x[x["sec"] == onde]
    if onde == "dist":
        return x[x["dist"]]
    return x


def _casa(rot: str, padrao: str, excluir: str | None) -> bool:
    if re.search(padrao, rot) and not (excluir and re.search(excluir, rot)):
        return True
    # palavras partidas pelo PDF ("R e su ltad o") — compara sem espaços
    rc = rot.replace(" ", "")
    pc = re.sub(r"\\b", "", padrao).replace(" ", "")      # mantém as âncoras ^ e $
    ec = excluir.replace(r"\b", "").replace(" ", "") if excluir else None
    try:
        return bool(re.search(pc, rc)) and not (ec and re.search(ec, rc))
    except re.error:
        return False


def mapear(linhas: pd.DataFrame) -> pd.DataFrame:
    """Linhas de UM documento (saída do leitor) → contas-chave em R$ mil."""
    if linhas is None or linhas.empty:
        return pd.DataFrame(columns=["conta", "valor_mil", "linha", "regra"])
    d = secoes(linhas.reset_index(drop=True))
    d["valor_mil"] = d["valor"] * d["unidade"].map(FATOR).fillna(1.0)
    achou: dict[str, tuple[float, str, str, int]] = {}
    for conta, dem, onde, padrao, qual, excluir in REGRAS:
        x = _filtro(d, dem, onde, com_titulos=(qual == "grupo"))
        hit = x[x["rot"].map(lambda r: _casa(r, padrao, excluir))]
        if hit.empty:
            continue
        if qual == "grupo":
            h = hit.iloc[0]
            if pd.notna(h["valor"]):
                achou[conta] = (h["valor_mil"], h["rubrica_nome"], "primeira", int(h["ordem"]))
            else:
                parar = "|".join(f"(?:{p})" for k, p in RX_VA.items() if k != conta) + "|" + RX_VA_FIM
                val, como = _valor_grupo(d, h, parar)
                if val is not None:
                    achou[conta] = (val, f"{h['rubrica_nome']} ({como})", "grupo", int(h["ordem"]))
            continue
        if qual == "soma":
            achou[conta] = (hit["valor_mil"].sum(), " + ".join(hit["rubrica_nome"].str[:40]), "soma", int(hit["ordem"].min()))
        elif qual == "max":
            h = hit.loc[hit["valor_mil"].abs().idxmax()]
            achou[conta] = (h["valor_mil"], h["rubrica_nome"], "maior", int(h["ordem"]))
        else:
            h = hit.iloc[0] if qual == "primeira" else hit.iloc[-1]
            achou[conta] = (h["valor_mil"], h["rubrica_nome"], qual, int(h["ordem"]))

    out: dict[str, tuple[float, str, str]] = {k: v[:3] for k, v in achou.items()}
    v = lambda k: achou[k][0] if k in achou else None  # noqa: E731

    # Ativo total: sem linha própria, vale o total do passivo + PL (identidade do Balanço)
    if "AT" not in achou and "TotPassPL" in achou:
        out["AT"] = (v("TotPassPL"), achou["TotPassPL"][1], "total do passivo + PL")
        achou["AT"] = achou["TotPassPL"]
    # PL: total explícito > linha-título com valor
    if "PL_total" in achou or "PL_cab" in achou:
        out["PL"] = out.pop("PL_total", None) or out["PL_cab"]
        out.pop("PL_cab", None)
    # Passivo exigível = PC + PNC; sem os dois, AT − PL
    if v("PC") is not None and v("PNC") is not None:
        out["PT"] = (v("PC") + v("PNC"), "PC + PNC", "derivada")
    elif v("AT") is not None and "PL" in out:
        out["PT"] = (v("AT") - out["PL"][0], "AT − PL", "derivada")
    # Dívida bruta
    partes = [k for k in ("Emprest_c", "Arrend_c", "Emprest_nc", "Arrend_nc") if k in achou]
    if partes:
        out["Divida"] = (sum(v(k) for k in partes), " + ".join(partes), "derivada")
        for lado in ("c", "nc"):
            ks = [k for k in (f"Emprest_{lado}", f"Arrend_{lado}") if k in achou]
            if ks:
                out[f"Emprest_{lado}"] = (sum(v(k) for k in ks), " + ".join(ks), "derivada")
    for k in ("Arrend_c", "Arrend_nc", "TotPassPL"):
        out.pop(k, None)

    # IR e CSLL (SIEST = corrente + diferido): linhas entre o LAIR e o lucro líquido.
    # Linha de total ("IR e CS") > IR e CS em linhas separadas (soma) > corrente + diferido
    dre = d[(d["demonstrativo"] == "DRE") & d["valor"].notna()]
    ini = achou["LAIR"][3] if "LAIR" in achou else -1
    fim = achou["LLE"][3] if "LLE" in achou else 10 ** 9
    tx = dre[(dre["ordem"] > ini) & (dre["ordem"] < fim) & dre["rot"].str.contains(RX_IR)
             & ~dre["rot"].str.contains(r"\bantes\b|por acao|a recolher|a pagar")]
    if not tx.empty:
        sem_sub = tx[~tx["rot"].str.contains(r"corrente|diferid")]
        total = sem_sub[sem_sub["rot"].str.contains(RX_IR_TOTAL)]
        if len(total):
            h = total.iloc[0]
            out["IR"] = (h["valor_mil"], h["rubrica_nome"], "total")
        elif len(sem_sub):
            out["IR"] = (sem_sub["valor_mil"].sum(), " + ".join(sem_sub["rubrica_nome"].str[:30]), "soma IR + CS")
        else:
            out["IR"] = (tx["valor_mil"].sum(), " + ".join(tx["rubrica_nome"].str[:30]), "soma corrente + diferido")

    # Subvenção: o SIEST a deixa fora de RL, LARF e FCO
    sub = v("Subv")
    if sub is not None and sub != 0:
        sub = abs(sub)
        out["Subv"] = (sub, out["Subv"][1], out["Subv"][2])
        pos_sub = achou["Subv"][3]
        for k in ("RL", "LARF"):
            if k in achou and achou[k][3] > pos_sub:   # subvenção somada acima da linha
                out[k] = (v(k) - sub, f"{achou[k][1]} − subvenção", "convenção SIEST")
    if "FCO_pdf" in achou:
        fco = v("FCO_pdf")
        if sub and "Subv_fin" not in achou:
            out["FCO"] = (fco - sub, f"{achou['FCO_pdf'][1]} − subvenção", "convenção SIEST")
            if "FCF" in achou:                       # e o SIEST a põe no financiamento
                out["FCF"] = (v("FCF") + sub, f"{achou['FCF'][1]} + subvenção", "convenção SIEST")
        else:
            out["FCO"] = (fco, achou["FCO_pdf"][1], achou["FCO_pdf"][2])
        out.pop("FCO_pdf")

    # LAIR: dependente sem tributo sobre o lucro não tem a linha → LAIR = LLE (+ IR, se houver)
    if "LAIR" not in out and "LLE" in out:
        ir = out["IR"][0] if "IR" in out else 0.0
        out["LAIR"] = (out["LLE"][0] - ir, "LLE − IR" if "IR" in out else "LLE (sem tributo sobre o lucro)", "derivada")
    # LARF no critério do SIEST: tudo o que é operacional, inclusive o que a empresa
    # põe abaixo do resultado financeiro (ganhos/perdas de capital — Codevasf; bens da
    # União — Infraero). Identidade do SIEST: LARF = LAIR − resultado financeiro − subvenção
    if "LAIR" in out and "ResFin" in out:
        out["LARF"] = (out["LAIR"][0] - out["ResFin"][0] - (out["Subv"][0] if "Subv" in out else 0.0),
                       "LAIR − resultado financeiro" + (" − subvenção" if "Subv" in out else ""), "identidade SIEST")
    out.pop("Subv_fin", None)
    # DVA, identidades do SIEST: capital próprio = lucro líquido (336 de 347 em 2025);
    # VA = pessoal + impostos + capital de terceiros + capital próprio (342 de 347)
    if "VA" in out or "VA_CapProp" in out:
        if "VA_CapProp" not in out and "LLE" in out and any(k in out for k in ("VA_Pessoal", "VA_Impostos")):
            out["VA_CapProp"] = (out["LLE"][0], "lucro líquido", "identidade SIEST")
        grupos = ["VA_Pessoal", "VA_Impostos", "VA_CapTerc", "VA_CapProp"]
        falta = [k for k in grupos if k not in out]
        if "VA" in out and len(falta) == 1:
            out[falta[0]] = (out["VA"][0] - sum(out[k][0] for k in grupos if k in out),
                             "VA − demais grupos", "identidade SIEST")

    # Capex vem negativo na DFC; no SIEST também (saída de caixa)
    if "Capex" in out:
        out["Capex"] = (-abs(out["Capex"][0]), out["Capex"][1], out["Capex"][2])

    return pd.DataFrame([{"conta": k, "valor_mil": val, "linha": lin, "regra": reg}
                         for k, (val, lin, reg) in out.items() if k in CONTAS],
                        columns=["conta", "valor_mil", "linha", "regra"])
