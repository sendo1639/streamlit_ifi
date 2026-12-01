"""
Teste automático do leitor + mapeamento contra o SIEST (mesma empresa e trimestre)
=================================================================================
Para cada documento lido, mapeia as contas-chave (mapear.py) e compara com o
SIEST 2025 (planilha "Base", R$ mil). Classes: igual (|dif| ≤ max(1,5; 0,5%)),
sinal, escala (×1000 ou ÷1000), diferente, não achou, sem SIEST.

Uso:
    python validar_siest.py --linhas linhas.pkl --siest siest.pkl|.xlsx [--saida comparacao.csv]
    (linhas.pkl = saída do leitor com colunas empresa, ano, trimestre)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mapear import CONTAS, mapear  # noqa: E402

# Pasta do coletor → "Empresa Abrev." no SIEST (a série usa o consolidado do grupo)
SIEST_NOME = {"CONCEICAO": "CONCEIÇÃO", "INFRA": "INFRA S.A.", "HEMOBRAS": "HEMOBRÁS",
              "NAV": "GRUPO NAV Brasil", "BNDES": "GRUPO BNDES", "CAIXA": "GRUPO CAIXA",
              "ENBPar": "GRUPO ENBPar", "BB": "GRUPO BB", "PETROBRAS": "GR. PETROBRAS"}


def carregar_siest(caminho: str) -> pd.Series:
    s = pd.read_pickle(caminho) if caminho.endswith(".pkl") else pd.read_excel(caminho, sheet_name="Base")
    s["tri"] = s["Periodicidade"].astype(str).str[0].astype(int)
    s["ano"] = s["Exercício"].astype(int)
    # "Fechado" (momento 3) prevalece sobre "Empresa" (1)
    s = s.sort_values("Momento Id.").drop_duplicates(["Empresa Abrev.", "ano", "tri", "Cód. Conta"], keep="last")
    return s.set_index(["Empresa Abrev.", "ano", "tri", "Cód. Conta"])["Valor (Em R$mil)"]


def classe(pdf, siest) -> str:
    if siest is None or pd.isna(siest):
        return "sem SIEST"
    if pdf is None or pd.isna(pdf):
        return "não achou" if siest != 0 else "zero no SIEST"
    tol = max(1.5, abs(siest) * 0.005)
    if abs(pdf - siest) <= tol:
        return "igual"
    if abs(pdf + siest) <= tol:
        return "sinal"
    if siest and (abs(pdf / 1000 - siest) <= tol or abs(pdf * 1000 - siest) <= max(tol, 1000)):
        return "escala"
    return "diferente"


def comparar(linhas: pd.DataFrame, siest: pd.Series, anos=None) -> pd.DataFrame:
    out = []
    for (emp, ano, tri), ext in linhas.groupby(["empresa", "ano", "trimestre"], sort=True):
        if anos and ano not in anos:
            continue
        m = mapear(ext).set_index("conta")
        nome = SIEST_NOME.get(emp, emp)
        for conta, (desc, codigos) in CONTAS.items():
            vals = [siest.get((nome, ano, tri, c)) for c in codigos]
            vals = [x for x in vals if x is not None and not pd.isna(x)]
            sv = float(sum(vals)) if vals else None
            pv = float(m.at[conta, "valor_mil"]) if conta in m.index else None
            out.append({"empresa": emp, "ano": ano, "tri": tri, "conta": conta, "siest": sv, "pdf": pv,
                        "classe": classe(pv, sv),
                        "linha": m.at[conta, "linha"] if conta in m.index else "",
                        "regra": m.at[conta, "regra"] if conta in m.index else ""})
    return pd.DataFrame(out)


def resumo(r: pd.DataFrame) -> None:
    ordem = ["igual", "sinal", "escala", "diferente", "não achou", "zero no SIEST", "sem SIEST"]
    c = r[r["classe"] != "sem SIEST"]
    with pd.option_context("display.width", 220, "display.max_rows", 200):
        t = pd.crosstab(c["conta"], c["classe"]).reindex(columns=[o for o in ordem if o in c["classe"].unique()], fill_value=0)
        t["% igual"] = (100 * t.get("igual", 0) / t.drop(columns=["zero no SIEST"], errors="ignore").sum(axis=1)).round(0)
        print(t.reindex([k for k in CONTAS if k in t.index]).to_string())
        e = pd.crosstab(c["empresa"], c["classe"]).reindex(columns=[o for o in ordem if o in c["classe"].unique()], fill_value=0)
        e["% igual"] = (100 * e.get("igual", 0) / e.drop(columns=["zero no SIEST"], errors="ignore").sum(axis=1)).round(0)
        print("\n" + e.sort_values("% igual").to_string())
    comp = c[c["classe"] != "zero no SIEST"]
    print(f"\nTOTAL: {int((comp['classe'] == 'igual').sum())} de {len(comp)} iguais "
          f"({100 * (comp['classe'] == 'igual').mean():.1f}%)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--linhas", required=True)
    ap.add_argument("--siest", required=True)
    ap.add_argument("--anos", nargs="+", type=int, default=[2025])
    ap.add_argument("--saida")
    a = ap.parse_args()
    r = comparar(pd.read_pickle(a.linhas), carregar_siest(a.siest), a.anos)
    if a.saida:
        r.to_csv(a.saida, sep=";", index=False, encoding="utf-8-sig")
    resumo(r)


if __name__ == "__main__":
    main()
