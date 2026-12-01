"""
Avalia o leitor contra a transcrição manual (gabarito) de 2022–2024.

Para cada empresa × ano × trimestre × demonstrativo:
  - acerto_valor: % das linhas do gabarito (com valor) cujo valor aparece
    no mesmo demonstrativo extraído pelo leitor;
  - acerto_par:   % cujo par (nome normalizado, valor) aparece;
  - extras:       linhas com valor extraídas que não estão no gabarito.

Uso:
    python avaliar_gabarito.py ECT INFRAERO SERPRO CDRJ [--anos 2022 2023 2024]
"""
import argparse
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from leitor import ler_pdf, normalizar_rotulo  # noqa: E402

PASTA_PDF = Path(r"U:\NovaRede_IFI\Dados\Desenvolvimento\EmpresasEstatais\contas_contábeis_pdf")
GABARITO = Path(r"U:\NovaRede_IFI\Dados\Desenvolvimento\EmpresasEstatais"
                r"\(em desenvolvimento) empresas_estatais_trimestral.xlsx")


def carregar_gabarito(cache: Path | None = None) -> pd.DataFrame:
    if cache and cache.exists():
        g = pd.read_pickle(cache)
    else:
        g = pd.read_excel(GABARITO, sheet_name=0)
        if cache:
            g.to_pickle(cache)
    g["demonstrativo"] = g["demosntrativo"].astype(str).str.strip()
    # Alguns valores foram digitados como texto ("1.234", "(56)") — converte
    txt = g["valor"].where(g["valor"].map(lambda x: isinstance(x, str)))
    conv = (txt.str.strip().str.replace(".", "", regex=False).str.replace(",", ".", regex=False)
            .str.replace(r"^\((.*)\)$", r"-\1", regex=True))
    g["valor"] = pd.to_numeric(g["valor"].where(txt.isna(), conv), errors="coerce")
    return g


# Nome na planilha → nome da pasta (quando diferem)
PASTA_DA_EMPRESA = {"ABGF": "AGBF", "NAV Brasil": "NAV", "HEMOBRÁS": "HEMOBRAS"}


def achar_pdf(empresa: str, ano: int, tri: int) -> Path | None:
    pasta = PASTA_DA_EMPRESA.get(empresa, empresa)
    for grupo in ("Não Dependentes", "Dependentes"):
        p = PASTA_PDF / grupo / pasta / str(ano) / f"{tri}tri_{ano}.pdf"
        if p.exists():
            return p
    return None


def comparar(g: pd.DataFrame, e: pd.DataFrame) -> dict:
    g = g[g["valor"].notna()]
    e = e[e["valor"].notna()] if not e.empty else e
    if g.empty:
        return {}
    vals_e = set(e["valor"].round(0)) if not e.empty else set()
    pares_e = set(zip(e["rubrica_nome"].map(normalizar_rotulo), e["valor"].round(0))) if not e.empty else set()
    # Alguns trimestres da planilha foram digitados em REAIS e o PDF está em milhares
    # (Codern 2022): compara na escala que mais casa e registra qual foi
    melhor = None
    for escala in (1, 1000):
        v = (g["valor"] / escala).round(0)
        ok_valor = v.isin(vals_e)
        if escala != 1:   # arredondamento de reais → milhares pode diferir em 1
            ok_valor = ok_valor | (v + 1).isin(vals_e) | (v - 1).isin(vals_e)
        if melhor is None or ok_valor.sum() > melhor[1].sum():
            melhor = (escala, ok_valor, v)
    escala, ok_valor, v = melhor
    ok_par = [(normalizar_rotulo(r), x) in pares_e for r, x in zip(g["rubrica_nome"], v)]
    extras = 0 if e.empty else int((~e["valor"].round(0).isin(set(v))).sum())
    return {"n_gab": len(g), "n_ext": len(e), "acerto_valor": ok_valor.mean() * 100,
            "acerto_par": pd.Series(ok_par).mean() * 100, "extras": extras,
            "escala_gabarito": "reais" if escala == 1000 else "",
            "faltando": list(g.loc[~ok_valor.values, "rubrica_nome"].astype(str).head(4))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("empresas", nargs="+")
    ap.add_argument("--anos", nargs="+", type=int, default=[2022, 2023, 2024])
    ap.add_argument("--cache")
    ap.add_argument("--saida")
    a = ap.parse_args()

    gab = carregar_gabarito(Path(a.cache) if a.cache else None)
    linhas = []
    for emp in a.empresas:
        for ano in a.anos:
            for tri in (1, 2, 3):
                pdf = achar_pdf(emp, ano, tri)
                g = gab[(gab["empresa"] == emp) & (gab["ano"] == ano) & (gab["trimestre"] == tri)]
                if pdf is None or g.empty:
                    continue
                try:
                    ext = ler_pdf(pdf, ano, tri, emp)
                except Exception as ex:  # um PDF problemático não derruba a avaliação
                    print(f"  ERRO {emp} {tri}T{ano}: {ex}")
                    ext = pd.DataFrame()
                for dem in ("Balanço", "DRE", "DFC", "DVA"):
                    gd = g[g["demonstrativo"] == dem]
                    ed = ext[ext["demonstrativo"] == dem] if not ext.empty else ext
                    r = comparar(gd, ed)
                    if r:
                        linhas.append({"empresa": emp, "periodo": f"{tri}T{ano}", "dem": dem, **r})
    res = pd.DataFrame(linhas)
    with pd.option_context("display.width", 250, "display.max_rows", 500, "display.max_colwidth", 80):
        print(res.drop(columns="faltando").round(0).to_string(index=False))
        print("\nResumo por empresa × demonstrativo (acerto_valor médio, %):")
        print(res.pivot_table(index="empresa", columns="dem", values="acerto_valor", aggfunc="mean").round(0))
        print("\nAcerto geral ponderado: %.1f%%" % (
            (res["acerto_valor"] * res["n_gab"]).sum() / res["n_gab"].sum()))
    if a.saida:
        res.to_csv(a.saida, sep=";", index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()
