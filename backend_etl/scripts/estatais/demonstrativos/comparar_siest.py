"""
Compara contas-chave extraídas dos PDFs com o SIEST (mesmo trimestre).

Contas-chave (código SIEST de 9 dígitos ↔ padrão do nome no demonstrativo):
  AT  Ativo total ............ 110000000 (Balanço)
  PL  Patrimônio líquido ..... 130000000 (Balanço)
  RL  Receita líquida ........ 230000000 (DRE)
  LLE Lucro/prejuízo líquido . 290000000 (DRE)
  FCO Caixa das atividades operacionais 319900000 (DFC)

Os padrões de nome aqui são um ESBOÇO do dicionário de mapeamento (etapa 4):
servem para medir se o informe da empresa é uma prévia confiável do SIEST.

Uso:
    python comparar_siest.py --siest CAMINHO.xlsx|.pkl ECT:1-4 INFRAERO:1-4 SERPRO:1-3 CDRJ:1-2 --ano 2025
"""
import argparse
import re
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from leitor import ler_pdf, normalizar_rotulo  # noqa: E402
from avaliar_gabarito import achar_pdf  # noqa: E402

CONTAS = {
    "AT": ("Balanço", 110000000, r"^(total (do )?ativo|ativo total)$", "primeira"),
    "PL": ("Balanço", 130000000, r"^(total (do )?)?patrimonio liquido( total)?$", "primeira"),
    "RL": ("DRE", 230000000, r"^receita (operacional )?liquida|^receitas? liquidas?", "primeira"),
    "LLE": ("DRE", 290000000, r"(lucro|resultado|prejuizo).*(liquido|do periodo|do exercicio|do trimestre)", "ultima"),
    "FCO": ("DFC", 319900000, r"(caixa|recursos).*(atividades operacionais|operacoes|operacional)"
                              r"|fluxo de caixa.*atividades operacionais", "primeira"),
}
EXCLUIR = r"\bantes\b|bruto|por acao|abrangente|atribuid|nao afetam|investimento|financiamento|inicio|final"


def achar_conta(ext: pd.DataFrame, conta: str):
    dem, _, padrao, qual = CONTAS[conta]
    d = ext[(ext["demonstrativo"] == dem) & ext["valor"].notna()].copy()
    d["rot"] = d["rubrica_nome"].map(normalizar_rotulo)

    def casa(r: str) -> bool:
        # Também sem espaços: PDFs com palavras quebradas ("R e su ltad o d o p e río d o")
        rc, pc, ec = r.replace(" ", ""), padrao.replace(" ", ""), EXCLUIR.replace(r"\b", "").replace(" ", "")
        return ((bool(re.search(padrao, r)) and not re.search(EXCLUIR, r))
                or (bool(re.search(pc, rc)) and not re.search(ec, rc)))
    hit = d[d["rot"].map(casa)]
    if hit.empty:
        return None, None
    linha = hit.iloc[0] if qual == "primeira" else hit.iloc[-1]
    fator = {"mil": 1, "unidade": 1 / 1000, "milhao": 1000}.get(linha["unidade"], 1)
    return linha["valor"] * fator, linha["rubrica_nome"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("alvos", nargs="+", help="EMPRESA:TRI_INI-TRI_FIM")
    ap.add_argument("--siest", required=True)
    ap.add_argument("--ano", type=int, default=2025)
    a = ap.parse_args()

    s = pd.read_pickle(a.siest) if a.siest.endswith(".pkl") else pd.read_excel(a.siest, sheet_name="Base")
    s["tri"] = s["per"].astype(str).str[0].astype(int)
    out = []
    for alvo in a.alvos:
        emp, faixa = alvo.split(":")
        t0, t1 = map(int, faixa.split("-"))
        for tri in range(t0, t1 + 1):
            pdf = achar_pdf(emp, a.ano, tri)
            if pdf is None:
                continue
            ext = ler_pdf(pdf, a.ano, tri, emp)
            for conta, (_, cod, _, _) in CONTAS.items():
                v_pdf, rot = achar_conta(ext, conta)
                sv = s[(s["empresa"].str.upper() == emp.upper()) & (s["ano"] == a.ano)
                       & (s["tri"] == tri) & (s["conta"] == cod)]["valor"]
                v_siest = float(sv.iloc[0]) if len(sv) else None
                dif = (None if v_pdf is None or not v_siest else (v_pdf / v_siest - 1) * 100)
                out.append({"empresa": emp, "periodo": f"{tri}T{a.ano}", "conta": conta,
                            "siest_mil": v_siest, "pdf_mil": v_pdf, "dif_pct": dif, "linha_pdf": rot})
    r = pd.DataFrame(out)
    with pd.option_context("display.width", 220, "display.max_rows", 300, "display.max_colwidth", 55):
        print(r.round(1).to_string(index=False))
        ok = r["dif_pct"].abs() < 0.5
        print(f"\nIguais ao SIEST (dif < 0,5%): {ok.sum()} de {r['dif_pct'].notna().sum()} comparáveis "
              f"| sem par no PDF: {r['pdf_mil'].isna().sum()} | sem par no SIEST: {r['siest_mil'].isna().sum()}")
    return r


if __name__ == "__main__":
    main()
