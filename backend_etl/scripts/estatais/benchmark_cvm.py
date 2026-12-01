"""
Base de comparação brasileira: contas-chave das companhias abertas não financeiras
=================================================================================
Para calibrar os limiares de risco com dados do país (como o FMI fez no estudo
do Quirguistão, SIP/2025/083, p.12–13: categoria 1 no percentil 90 e categoria
2 na mediana das empresas do país), mapeia as demonstrações anuais (DFP) de
todas as companhias abertas da CVM com o mesmo cvm.py usado para as estatais.

Não financeira = DRE no leiaute padrão ("Receita de Venda de Bens e/ou
Serviços"); ficam fora bancos, seguradoras e companhias sem receita. Visão
consolidada quando houver.

Uso:
    python benchmark_cvm.py --anos 2023 2024 2025
Saída: data/processed/benchmark_cvm_contas.csv (cnpj, empresa, ano, conta, valor_mil)
"""
from __future__ import annotations

import argparse
import re
import sys
import warnings
import zipfile
from pathlib import Path

import pandas as pd

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI / "demonstrativos"))
from coletar import nova_sessao, zip_cvm  # noqa: E402
from cvm import _achar, carregar, mapear_cvm  # noqa: E402

warnings.filterwarnings("ignore", "This pattern is interpreted as a regular expression")
SAIDA = AQUI.parents[2] / "data" / "processed" / "benchmark_cvm_contas.csv"
DEMS = ("BPA", "BPP", "DRE", "DFC_MI", "DFC_MD", "DVA")


def linhas_do_ano(ano: int) -> pd.DataFrame:
    """Todas as linhas da DFP do ano, no formato dos CSVs do coletor (demonstrativo, visao)."""
    z_path = zip_cvm("DFP", ano, nova_sessao())
    if z_path is None:
        raise SystemExit(f"DFP {ano} ainda não está na CVM")
    partes = []
    with zipfile.ZipFile(z_path) as z:
        for nome in z.namelist():
            m = re.match(rf"dfp_cia_aberta_({'|'.join(DEMS)})_(con|ind)_{ano}\.csv$", nome)
            if m:
                d = pd.read_csv(z.open(nome), sep=";", encoding="latin1", dtype=str)
                partes.append(d.assign(demonstrativo=m[1], visao={"con": "consolidado", "ind": "individual"}[m[2]]))
    d = pd.concat(partes, ignore_index=True)
    d = d[d.DT_REFER.str.startswith(str(ano))]
    d["VERSAO"] = d.VERSAO.astype(int)
    return d[d.VERSAO == d.groupby("CNPJ_CIA").VERSAO.transform("max")]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--anos", nargs="+", type=int, default=[2023, 2024, 2025])
    ap.add_argument("--saida", type=Path, default=SAIDA)
    a = ap.parse_args()
    out = []
    for ano in a.anos:
        d = linhas_do_ano(ano)
        nao_fin = set(d[(d.demonstrativo == "DRE") & (d.CD_CONTA == "3.01")
                        & d.DS_CONTA.str.contains(r"^Receita de Venda", case=False)].CNPJ_CIA)
        d = d[d.CNPJ_CIA.isin(nao_fin)]
        print(f"{ano}: {len(nao_fin)} companhias não financeiras", flush=True)
        for cnpj, g in d.groupby("CNPJ_CIA"):
            try:
                m = mapear_cvm(g)
                pl_ini, _ = _achar(carregar(g, ordem="PENÚLTIMO"), "BPP", r"^patrimonio liquido", 2)
            except Exception as e:  # leiaute fora do padrão: registra e segue
                print("  pulei", cnpj, type(e).__name__, str(e)[:80])
                continue
            if pl_ini is not None:
                m = pd.concat([m, pd.DataFrame([{"conta": "PL_ini", "valor_mil": pl_ini}])], ignore_index=True)
            out.append(m[["conta", "valor_mil"]].assign(cnpj=cnpj, empresa=g.DENOM_CIA.iat[0], ano=ano))
    r = pd.concat(out, ignore_index=True)[["cnpj", "empresa", "ano", "conta", "valor_mil"]]
    r.to_csv(a.saida, sep=";", index=False, encoding="utf-8-sig")
    print(f"{r.groupby('ano').cnpj.nunique().to_dict()} companhias → {a.saida}")


if __name__ == "__main__":
    main()
