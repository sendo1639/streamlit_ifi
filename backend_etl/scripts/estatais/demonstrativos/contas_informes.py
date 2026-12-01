"""
Contas-chave dos informes das empresas → CSV na pasta da rede
=============================================================
Junta as duas fontes de informes trimestrais coletadas pelo coletar.py:
  - PDFs: leitor.py (linhas) → mapear.py (contas-chave);
  - CSVs da CVM (BB, BNB, BASA, Petrobras, Telebras): cvm.py.
Enquanto a tabela `estatais_informes` não existe no BigQuery, a saída é um CSV
longo na pasta da rede (RAIZ/contas_informes.csv), uma linha por empresa ×
período × conta, em R$ mil e no critério do SIEST.

Cache: as linhas lidas de cada PDF ficam em RAIZ/_cache_linhas; só PDFs novos
(ou trocados) são lidos de novo.

Uso:
    python contas_informes.py                 # anos padrão: ano passado e o atual
    python contas_informes.py --anos 2025 2026 --processos 6

Exceções (decisão de 17/11/2026: seguir o critério do SIEST):
  - BNDES: a pasta tem as demonstrações em IFRS; o SIEST usa o BR GAAP → fora.
  - BB: o CSV da CVM é o consolidado em IFRS; o "GRUPO BB" do SIEST é BR GAAP → fora.
"""
from __future__ import annotations

import argparse
import re
import sys
import time
import traceback
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import date
from pathlib import Path

import pandas as pd

AQUI = Path(__file__).resolve().parent
sys.path.insert(0, str(AQUI))
from coletar import RAIZ  # noqa: E402
from fontes import FONTES  # noqa: E402

warnings.filterwarnings("ignore", "This pattern is interpreted as a regular expression")

CACHE = RAIZ / "_cache_linhas"
SAIDA = RAIZ / "contas_informes.csv"
FORA_DO_CRITERIO = {"BNDES": "IFRS (SIEST usa BR GAAP)", "BB": "CVM em IFRS (SIEST usa BR GAAP)"}
# Pasta do coletor → "Empresa Abrev." no SIEST (a série usa o consolidado do grupo)
SIEST_NOME = {"CONCEICAO": "CONCEIÇÃO", "INFRA": "INFRA S.A.", "HEMOBRAS": "HEMOBRÁS",
              "NAV": "GRUPO NAV Brasil", "BNDES": "GRUPO BNDES", "CAIXA": "GRUPO CAIXA",
              "ENBPar": "GRUPO ENBPar", "BB": "GRUPO BB", "PETROBRAS": "GR. PETROBRAS"}


def _versao(p: Path) -> int:
    m = re.search(r"_v(\d+)$", p.stem)
    return int(m[1]) if m else 1


def documentos(anos: list[int]) -> list[tuple[str, int, int, str, Path]]:
    """(empresa, ano, tri, tipo, caminho) — um documento por período, a versão mais nova."""
    man = pd.read_csv(RAIZ / "manifesto_coleta.csv", sep=";", dtype=str).fillna("")
    out = []
    for emp, cfg in FONTES.items():
        pasta = RAIZ / cfg.get("grupo", "Não Dependentes") / cfg.get("pasta", emp)
        cvm = cfg["estrategia"] == "cvm"
        for ano in anos:
            d = pasta / str(ano)
            if not d.exists():
                continue
            for tri in (1, 2, 3, 4):
                pref = "cvm_" if cvm else ""
                ext = "csv" if cvm else "pdf"
                bases = [f"{pref}anual_{ano}", f"{pref}4tri_{ano}"] if tri == 4 else [f"{pref}{tri}tri_{ano}"]
                cands = [p for b in bases for p in d.glob(f"{b}*.{ext}")
                         if re.fullmatch(rf"{re.escape(b)}(_v\d+)?", p.stem)]
                if not cands and not cvm:  # nome livre reconhecido pelo coletor ("já tinha (nome)")
                    m = man[(man.empresa == emp) & (man.ano == str(ano)) & (man.tri == str(tri))
                            & man.status.str.startswith("já tinha (")]
                    cands = [d / re.search(r"\((.+)\)", s)[1] for s in m.status]
                    cands = [p for p in cands if p.exists()]
                if cands:
                    out.append((emp, ano, tri, "cvm" if cvm else "pdf", max(cands, key=_versao)))
    return out


def _cache(p: Path) -> Path:
    st = p.stat()
    return CACHE / p.parent.parent.name / p.parent.name / f"{p.stem}_{st.st_size}_{int(st.st_mtime)}.pkl"


def ler_linhas(emp: str, ano: int, tri: int, caminho: str) -> pd.DataFrame:
    """Linhas do leitor para um PDF, do cache quando o arquivo não mudou."""
    p = Path(caminho)
    c = _cache(p)
    if c.exists():
        return pd.read_pickle(c)
    from leitor import ler_pdf
    ext = ler_pdf(str(p), ano, tri, emp)
    c.parent.mkdir(parents=True, exist_ok=True)
    ext.to_pickle(c)
    return ext


def contas_do_documento(emp: str, ano: int, tri: int, tipo: str, caminho: str) -> pd.DataFrame:
    if tipo == "cvm":
        from cvm import mapear_cvm
        m = mapear_cvm(caminho, emp)
    else:
        from mapear import mapear
        ext = ler_linhas(emp, ano, tri, caminho)
        m = mapear(ext) if not ext.empty else pd.DataFrame(columns=["conta", "valor_mil", "linha", "regra"])
    return m.assign(empresa=emp, empresa_siest=SIEST_NOME.get(emp, emp), ano=ano, tri=tri,
                    fonte=f"informe ({tipo.upper()})", arquivo=Path(caminho).name)


def main():
    hoje = date.today().year
    ap = argparse.ArgumentParser()
    ap.add_argument("--anos", nargs="+", type=int, default=[hoje - 1, hoje])
    ap.add_argument("--processos", type=int, default=6)
    ap.add_argument("--saida", type=Path, default=SAIDA)
    a = ap.parse_args()

    docs = [d for d in documentos(a.anos) if d[0] not in FORA_DO_CRITERIO]
    novos = sum(1 for d in docs if d[3] == "pdf" and not _cache(d[4]).exists())
    print(f"{len(docs)} documentos ({novos} PDFs a ler; o resto vem do cache ou é CSV da CVM)", flush=True)
    partes, erros, t0 = [], [], time.time()
    with ProcessPoolExecutor(a.processos) as ex:
        fut = {ex.submit(contas_do_documento, e, an, t, tp, str(p)): (e, an, t, p.name) for e, an, t, tp, p in docs}
        for i, f in enumerate(as_completed(fut), 1):
            try:
                partes.append(f.result())
            except Exception:
                erros.append((*fut[f], traceback.format_exc(limit=1).strip().splitlines()[-1][:150]))
            if i % 25 == 0:
                print(f"  {i}/{len(docs)} ({time.time() - t0:.0f}s)", flush=True)
    df = pd.concat(partes, ignore_index=True)
    cols = ["empresa", "empresa_siest", "ano", "tri", "conta", "valor_mil", "fonte", "arquivo", "regra", "linha"]
    df = df[cols].sort_values(["empresa", "ano", "tri", "conta"])
    # CSV anterior, se houver, fica para os anos fora desta rodada
    if a.saida.exists():
        ant = pd.read_csv(a.saida, sep=";", dtype={"ano": int, "tri": int})
        df = pd.concat([ant[~ant.ano.isin(a.anos)], df], ignore_index=True)
    df.to_csv(a.saida, sep=";", index=False, encoding="utf-8-sig")
    print(f"{len(df)} linhas → {a.saida}")
    print(df[df.ano.isin(a.anos)].groupby(["ano", "tri"]).empresa.nunique().rename("empresas").to_string())
    for e in erros:
        print("ERRO", *e)


if __name__ == "__main__":
    main()
