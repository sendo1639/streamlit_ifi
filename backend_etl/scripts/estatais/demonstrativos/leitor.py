"""
Leitor de demonstrativos contábeis das estatais — PDF → linhas
===============================================================
Lê o PDF trimestral/anual publicado pela própria empresa e devolve, para
cada demonstrativo (Balanço, DRE, DFC, DVA), TODAS as linhas: nome da conta,
nota explicativa e o valor da coluna de referência — mesmo critério da
transcrição manual de 2022–2024:
  - Balanço: saldo na data de referência (fim do trimestre);
  - DRE, DFC, DVA: acumulado do ano até o trimestre, ano corrente.
Os valores de todas as colunas ficam em 'colunas_json' (auditoria).

Como funciona (sem regra fixa por layout):
  0. Preparo da página: tabela desenhada de lado é girada; camada de OCR
     invisível sobreposta ao texto real sai (ou fica sozinha, se o texto real
     for ilegível); pontos-guia ("Caixa........") e letras duplicadas saem.
  1. pdfplumber dá cada palavra com sua posição na página; palavras são
     agrupadas em linhas e fragmentos numéricos colados são unidos
     (ex.: "2" + "11.467" → "211.467").
  2. Linhas-título ("Balanço Patrimonial", "Demonstração do Resultado"...)
     abrem seções; a leitura para no início das notas explicativas.
  3. Em cada página da seção, a linha de cabeçalho com datas/anos define as
     colunas; o período de cada coluna (3, 6, 9, 12 meses / acumulado) vem
     do texto acima dela ("três meses", "Acumulado do exercício",
     data inicial 01/01...). Balanço com Ativo e Passivo lado a lado é
     separado em dois lados.
  4. Cada número é atribuído à coluna mais próxima na horizontal; o que
     sobra à esquerda é nome da conta ou nota explicativa.
  Particularidades de uma empresa (ex.: coluna fixa) vão em
  config_empresas.json — não no código.

Uso:
    python leitor.py ARQUIVO.pdf --ano 2024 --trimestre 3 [--saida linhas.csv]
"""
from __future__ import annotations

import argparse
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd
import pdfplumber

DIR = Path(__file__).resolve().parent
ARQ_CONFIG = DIR / "config_empresas.json"

TOL_LINHA = 3.0        # pt — palavras com 'top' até essa distância = mesma linha
GAP_FRAGMENTO = 1.6    # pt — fragmentos numéricos mais próximos que isso são unidos
NOME_DEM = {"BP": "Balanço", "DRE": "DRE", "DFC": "DFC", "DVA": "DVA"}
FIM_TRIMESTRE = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
MESES = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6,
         "jul": 7, "ago": 8, "set": 9, "out": 10, "nov": 11, "dez": 12}

RE_FRAG = re.compile(r"^[\(\)\-–\d\.,]+$")
RE_VALOR = re.compile(r"^\(?-?(\d{1,3}(\.\d{3})+|\d+)(,\d+)?\)?-?$")
RE_TRACO = re.compile(r"^[-–—]+$")
RE_NUM_BR = re.compile(r"\(?-?\d{1,3}(?:\.\d{3})+(?:,\d+)?\)?")
RE_NOTA = re.compile(r"^\d{1,2}([\.\-]\d{1,2}){0,3}[a-z]?$")
RE_DATA = re.compile(r"^(\d{1,2})[/\.](\d{1,2})[/\.](\d{4}|\d{2})$")
RE_DATA_MES = re.compile(r"^(\d{1,2})[/\.\-](jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)[a-z]*[/\.\-](\d{4}|\d{2})$")
RE_MESANO_NUM = re.compile(r"^(\d{1,2})/((19|20)\d{2})$")     # "06/2023"
RE_DATA_CORTADA = re.compile(r"^(\d{1,2}[/\.]\d{1,2}[/\.]|(jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)[a-z]*[/\.\-]*)\d{3}$",
                             re.I)   # "31/03/202" — último dígito na linha de baixo ou perdido
RE_MESANO = re.compile(r"^(jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)[a-z]*[/\.\-]*(\d{2}|\d{4})$")
RE_TRIANO = re.compile(r"^(\d[ºo°]?)?(trim|tri|sem)[a-z]*[/\.\-]*((19|20)\d{2})$")   # "Trim./2021"
RE_ANO = re.compile(r"^(19|20)\d{2}$")
RE_FRASE_DATA = re.compile(r"(19|20)\d{2} e (19|20)\d{2}|(janeiro|fevereiro|marco|abril|maio|junho|julho|agosto"
                           r"|setembro|outubro|novembro|dezembro) de (19|20)\d{2} e "
                           r"|\d{2,4} e \d{1,2}[/\.]\d{1,2}[/\.]\d{2,4}")   # "findos em 31/03/2022 e 31/03/2021"
PALAVRAS_NOTA = {"nota", "notas", "ne", "nota(s)", "ref", "ref."}

# Títulos — testados nesta ordem sobre o texto da linha sem acento, minúsculo
TITULOS = [
    ("DRA", r"resultados? abrangentes?"),
    ("DMPL", r"mutac(ao|oes) d[oe]s? patrimonio"),
    ("DFC", r"demonstrac(ao|oes) d[oe]s? fluxos? de caixa|^dfc\b"),
    ("DVA", r"demonstrac(ao|oes) d[oe]s? valor(es)? adicionados?|^dva\b"),
    ("BP", r"balanc[oa]s? patrimonia(l|is)"),
    ("DRE", r"demonstrac(ao|oes) d[oe]s? resultados?\b|^dre\b"),
]
RE_INICIO_NOTAS = re.compile(
    r"^(nota\s+)?1\s*[\.\-–)]?\s*(contexto|informac|a companhia|a empresa|operac|entidade|constituic)")
RE_UNIDADE = [("mil", r"milhares|r\$\s*mil\b|em mil\b|reais mil\b"), ("milhao", r"milh(oes|ao)"),
              ("unidade", r"em reais\b(?!\s*mil)|r\$ ?1,00|em r\$\)|em r\$ ?1\)")]
# Linhas que citam unidade mas não falam dos demonstrativos: lucro por ação,
# sumário das notas ("23 Remuneração ... (valores em reais) ......")
RE_UNIDADE_IGNORAR = re.compile(r"por acao|por lote|\.{5,}|remunerac|pessoal-chave|aproximadamente")
RE_UNIDADE_PARENTESE = re.compile(r"\(\s*(valores )?(expressos )?em (milhares|milhoes|reais|r\$)")


def sem_acento(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


def normalizar_rotulo(s) -> str:
    """Rótulo para comparação: sem acento, dígitos e pontuação."""
    s = sem_acento(str(s))
    s = re.sub(r"[^a-z ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def para_numero(txt: str):
    t = txt.strip()
    if RE_TRACO.match(t):
        return 0.0
    neg = t.startswith("(") or t.startswith("-") or t.endswith("-") or t.endswith(")")
    t = t.strip("()-")
    t = t.replace(".", "").replace(",", ".")
    try:
        v = float(t)
    except ValueError:
        return None
    return -v if neg else v


# ==============================================================================
# PALAVRAS E LINHAS
# ==============================================================================
@dataclass
class Palavra:
    texto: str
    x0: float
    x1: float
    top: float

    @property
    def centro(self):
        return (self.x0 + self.x1) / 2


@dataclass
class Linha:
    pagina: int
    top: float
    palavras: list

    @property
    def texto(self):
        return " ".join(p.texto for p in self.palavras)


def fragmentado(ws: list) -> bool:
    """Texto quebrado em letras soltas ("R e c e i t a") ou pedaços ("C irc u la n te")."""
    alfa = sorted(len(w["text"]) for w in ws if re.search(r"[A-Za-zÀ-ú]", w["text"]))
    if not alfa:
        return False
    letras = sum(1 for n in alfa if n == 1)
    return letras > 0.3 * len(alfa) or alfa[len(alfa) // 2] <= 3


def palavras_adaptativas(pg) -> list:
    """Monta palavras a partir dos caracteres com limiar de espaço POR LINHA:
    em texto com espaçamento entre letras, só quebra onde o espaço é bem maior
    que o espaço típico entre letras daquela linha."""
    # Inclui caracteres "não verticais": a NAV desenha a tabela com matriz de
    # transformação e o pdfplumber os marca upright=False (causa da fragmentação)
    chars = sorted(pg.chars, key=lambda c: (round(c["top"]), c["x0"]))
    linhas = []
    for c in chars:
        if linhas and abs(c["top"] - linhas[-1][0]) <= 2:
            linhas[-1][1].append(c)
        else:
            linhas.append([c["top"], [c]])
    ws = []
    for top, cs in linhas:
        cs = sorted(cs, key=lambda c: c["x0"])
        gaps = sorted(b["x0"] - a["x1"] for a, b in zip(cs, cs[1:]) if a["text"].strip() and b["text"].strip())
        med = gaps[len(gaps) // 2] if gaps else 0
        limiar = max(med * 2.2, med + 1.5)
        atual = None
        for a in cs:
            if not a["text"].strip():
                atual = None if atual is None else ws.append(atual)
                continue
            if atual and a["x0"] - atual["x1"] <= limiar:
                atual["text"] += a["text"]
                atual["x1"] = a["x1"]
            else:
                if atual:
                    ws.append(atual)
                atual = {"text": a["text"], "x0": a["x0"], "x1": a["x1"], "top": a["top"]}
        if atual:
            ws.append(atual)
    return ws


def endireitar(pdf, pg):
    """Página com a tabela desenhada de lado (Codern 1T2022: Balanço girado 90°,
    texto saindo "orbmezed"): reabre a página com /Rotate para o texto ficar na
    horizontal. Só gira com rotação pura (matriz 0, b, c, 0) na maioria dos
    caracteres — a NAV usa matriz "torta" e é tratada em palavras_adaptativas."""
    cs = pg.chars
    if not cs:
        return pg
    girados = [c for c in cs if abs(c["matrix"][0]) < 0.1 * abs(c["matrix"][1])]
    if len(girados) < 0.6 * len(cs):
        return pg
    sobe = sum(1 for c in girados if c["matrix"][1] > 0)
    giro = 90 if sobe >= len(girados) / 2 else 270
    obj = pg.page_obj
    original, original_rot = obj.attrs.get("Rotate", 0), obj.rotate
    obj.attrs["Rotate"] = obj.rotate = (pg.rotation + giro) % 360   # pdfminer lê .rotate
    try:
        novo = pdfplumber.page.Page(pdf, obj, page_number=pg.page_number, initial_doctop=pg.initial_doctop)
        _ = novo.chars    # força a leitura com a rotação nova
    finally:
        obj.attrs["Rotate"], obj.rotate = original, original_rot
    return novo


def sem_pontilhado(pg):
    """Remove pontos-guia ("Caixa e equivalentes..........  2.342.191").
    Na APS a corrente de pontos atravessa os números e os pontos se misturam
    aos dígitos ("2....3..4..2"). Ponto de milhar = encostado em dígito dos dois
    lados, na mesma altura — esse fica. Os demais pontos que formam corrente
    (>= 4, um perto do outro, mesmo com dígitos no meio) saem."""
    pontos, digitos = [], {}
    for c in pg.chars:
        if c["text"] in ".·…":
            pontos.append(c)
        elif c["text"].isdigit():
            digitos.setdefault(round(c["top"]), []).append(c)

    def de_numero(p) -> bool:
        viz = [d for k in (round(p["top"]) - 1, round(p["top"]), round(p["top"]) + 1)
               for d in digitos.get(k, []) if abs(d["top"] - p["top"]) < 0.4]
        return (any(abs(d["x1"] - p["x0"]) < 0.8 for d in viz)
                and any(abs(d["x0"] - p["x1"]) < 0.8 for d in viz))

    por_altura = {}
    for p in pontos:
        if not de_numero(p):
            por_altura.setdefault(round(p["top"] * 2) / 2, []).append(p)
    remover = set()
    for cs in por_altura.values():
        cs.sort(key=lambda c: c["x0"])
        corrida = []
        for c in cs + [None]:
            if c is not None and (not corrida or c["x0"] - corrida[-1]["x1"] <= 4):
                corrida.append(c)
                continue
            if len(corrida) >= 4:
                remover |= {(k["x0"], k["top"]) for k in corrida}
            corrida = [c] if c is not None else []
    if not remover:
        return pg
    return pg.filter(lambda o: not (o.get("object_type") == "char" and (o.get("x0"), o.get("top")) in remover))


def sem_camada_ocr(pg):
    """Camada de OCR invisível ("GlyphLessFont", do Tesseract) sobreposta ao
    texto real duplica tudo (PPSA: "DDEEMMOONNSSTTRRAA", números em duas
    linhas). Com texto real suficiente na página, a camada sai; em página só
    escaneada ela é o único texto e fica."""
    ocr = sum(1 for c in pg.chars if "GlyphLess" in c.get("fontname", ""))
    if not ocr:
        return pg
    real = sum(1 for c in pg.chars if "GlyphLess" not in c.get("fontname", ""))
    if real < 0.5 * ocr:
        return pg
    so_real = pg.filter(lambda o: not (o.get("object_type") == "char" and "GlyphLess" in o.get("fontname", "")))
    so_ocr = pg.filter(lambda o: not (o.get("object_type") == "char" and "GlyphLess" not in o.get("fontname", "")))
    # CMB 2T2023: o texto "real" usa fonte sem mapeamento ("(cid:12)", "LMNOM") e a
    # camada de OCR é a única legível — aí fica só ela
    if taxa_vocabulario(so_real) < 0.3 * taxa_vocabulario(so_ocr):
        return so_ocr
    return so_real


VOCABULARIO = {"de", "do", "da", "dos", "das", "e", "em", "a", "o", "total", "caixa", "ativo", "passivo",
               "receita", "receitas", "resultado", "nota", "notas", "capital", "lucro", "custo", "custos",
               "despesas", "circulante", "social", "liquido", "liquida", "financeiras", "outros", "outras",
               "valor", "impostos", "provisao", "provisoes", "periodo", "exercicio", "patrimonio"}


def taxa_vocabulario(pg) -> float:
    """Fração das palavras da página que são palavras comuns de demonstrativo
    (mede se o texto é legível ou lixo de fonte sem mapeamento)."""
    ws = [sem_acento(w["text"]).strip(".,:;()") for w in pg.extract_words(x_tolerance=2)]
    ws = [w for w in ws if w]
    return sum(w in VOCABULARIO for w in ws) / len(ws) if ws else 0.0


def limpar_numero(txt: str) -> str:
    """Sobras de pontos-guia dentro de números: "996..168" → "996.168";
    "5.188.99.1." (agrupamento impossível, >= 5 dígitos) → "5188991"."""
    if not re.fullmatch(r"\(?-?[\d\.,]+\)?-?", txt) or RE_VALOR.match(txt):
        return txt
    t = re.sub(r"\.{2,}", ".", txt)
    if RE_VALOR.match(t):
        return t
    miolo = t.strip("()-").rstrip(".")
    if sum(ch.isdigit() for ch in miolo) >= 5 and re.search(r"(^|\.)\d{3}(\.|$|,)", miolo):
        sinal_a = "(" if t.startswith("(") else ("-" if t.startswith("-") else "")
        sinal_f = ")" if t.endswith(")") else ""
        return sinal_a + miolo.replace(".", "") + sinal_f
    return t


def juntar_milhar_partido(ps: list) -> list:
    """OCR troca o ponto de milhar por espaço: "(45 650)", "(358. 253)", "2 008"
    (BASA 2T2022). Junta só pedaços colados (<= 4pt), o 2º com exatamente 3
    dígitos e parênteses coerentes — números de colunas vizinhas nunca ficam
    tão perto."""
    out = []
    for p in ps:
        a = out[-1] if out else None
        if (a is not None and p.x0 - a.x1 <= 4
                and re.fullmatch(r"\(?-?\d{1,3}(\.\d{3})*\.?", a.texto)
                and re.fullmatch(r"\d{3}(\.\d{3})*(,\d+)?\)?", p.texto)
                and a.texto.startswith("(") == p.texto.endswith(")")):
            out[-1] = Palavra(a.texto.rstrip(".") + "." + p.texto, a.x0, p.x1, a.top)
        else:
            out.append(p)
    return out


def linhas_da_pagina(pg, num_pagina: int) -> list:
    pg = sem_pontilhado(sem_camada_ocr(pg).dedupe_chars(tolerance=1))
    # Página com texto espaçado letra a letra ("R e c e i t a"): aumenta a
    # tolerância até as letras voltarem a formar palavras
    for tol in (1.5, 2.5, 3.5, 5.0):
        ws = pg.extract_words(x_tolerance=tol, y_tolerance=2, keep_blank_chars=False)
        if not fragmentado(ws):
            break
    else:
        # Espaçamento irregular: limiar adaptativo por linha (NAV 2T2024)
        ws_adapt = palavras_adaptativas(pg)
        if ws_adapt and not fragmentado(ws_adapt):
            ws = ws_adapt
    ws = sorted(ws, key=lambda w: (round(w["top"], 1), w["x0"]))
    grupos = []
    for w in ws:
        if grupos and abs(w["top"] - grupos[-1][0]) <= TOL_LINHA:
            grupos[-1][1].append(w)
        else:
            grupos.append([w["top"], [w]])
    linhas = []
    for top, g in grupos:
        g = sorted(g, key=lambda w: w["x0"])
        unidas = []
        for w in g:
            p = Palavra(w["text"], w["x0"], w["x1"], w["top"])
            if (unidas and RE_FRAG.match(p.texto) and RE_FRAG.match(unidas[-1].texto)
                    and p.x0 - unidas[-1].x1 <= GAP_FRAGMENTO):
                u = unidas[-1]
                unidas[-1] = Palavra(u.texto + p.texto, u.x0, max(u.x1, p.x1), u.top)
            else:
                unidas.append(p)
        # Números colados ("(815.424)(801.215)", "341.102562.489") viram palavras
        # separadas, com a largura repartida pelo nº de caracteres
        separadas = []
        for p in unidas:
            partes = RE_NUM_BR.findall(p.texto)
            if len(partes) >= 2 and "".join(partes) == p.texto:
                x, passo = p.x0, (p.x1 - p.x0) / len(p.texto)
                for parte in partes:
                    separadas.append(Palavra(parte, x, x + passo * len(parte), p.top))
                    x += passo * len(parte)
            else:
                separadas.append(p)
        for p in separadas:
            p.texto = limpar_numero(p.texto)
        linhas.append(Linha(num_pagina, top, juntar_milhar_partido(separadas)))
    # Data com o último dígito na linha de baixo ("31/03/202" + "2"): junta
    for i, ln in enumerate(linhas):
        for p in ln.palavras:
            if not RE_DATA_CORTADA.match(p.texto):
                continue
            for prox in linhas[i + 1: i + 3]:
                if prox.top - ln.top > 18:
                    break
                dig = next((q for q in prox.palavras if re.fullmatch(r"\d", q.texto)
                            and p.x0 <= q.x0 <= p.x1 + 6), None)
                if dig:
                    p.texto += dig.texto
                    p.x1 = max(p.x1, dig.x1)
                    prox.palavras.remove(dig)
                    break
    return [ln for ln in linhas if ln.palavras]


def assinatura_conteudo(texto_pagina: str) -> str | None:
    """Tipo do demonstrativo pelo conteúdo — para página SEM título (Ceasaminas:
    DVA sob o cabeçalho "Notas explicativas..."). Conservador: só sinais fortes."""
    t = re.sub(r"\s+", " ", sem_acento(texto_pagina))
    if t.count("valor adicionado") >= 2:
        return "DVA"
    if "atividades operacionais" in t and re.search(r"atividades de (investimento|financiamento)", t):
        return "DFC"
    if re.search(r"total do ativo|ativo total|total do passivo", t):
        return "BP"
    return None


RE_ADJETIVO_TITULO = re.compile(
    r"\b(intermediari[ao]s?|condensad[ao]s?|consolidad[ao]s?|individua(l|is)|resumid[ao]s?)\b ?")
# Frases do relatório do auditor/notas que citam demonstrativos ("As demonstrações do
# valor adicionado (DVA) referente ao período...") não são título
PRIMEIRA_PALAVRA_FRASE = {"as", "os", "a", "o", "essas", "estas", "nossa", "nossas", "em", "de", "das",
                          "dos", "com", "para", "conforme", "sobre", "e", "no", "na", "nas", "nos"}


def tipo_titulo(linha: Linha):
    """Se a linha é título de demonstrativo, devolve o tipo (BP, DRE, ...)."""
    # Título desenhado letra a letra ("B a la n ç o P a trim o n ia l - A tiv o" — NAV):
    # o nº de "palavras" não diz nada; o limite passa a ser o tamanho do texto
    curtas = sum(1 for p in linha.palavras if len(p.texto) <= 2)
    picada = len(linha.palavras) >= 6 and curtas > 0.5 * len(linha.palavras)
    if picada and len(re.sub(r"\s+", "", linha.texto)) > 90:
        return None
    if not picada and len(linha.palavras) > 22:
        return None
    t = sem_acento(linha.texto).strip()
    # Linha com valores não é título — anos ("EM 31 DE MARÇO DE 2022 E ... 2021") não contam
    if sum(1 for p in linha.palavras if RE_VALOR.match(p.texto) and len(p.texto) > 3
           and not RE_ANO.match(p.texto)) >= 2:
        return None
    primeira = t.split(" ", 1)[0] if t else ""
    if primeira in PRIMEIRA_PALAVRA_FRASE or (len(linha.palavras) > 15 and not linha.texto.isupper()
                                              and not picada):
        return None
    t = RE_ADJETIVO_TITULO.sub("", t)   # "demonstração intermediária de resultado"
    for tipo, padrao in TITULOS:
        m = re.search(padrao, t)
        if m and m.start() <= 25:
            # Texto antes do nome: vazio, prefixo com separador ("DFs Individuais / ",
            # "NOTA 22 – ") ou maiúsculas. "impacto na Demonstração de Resultado" é frase.
            # Prefixo procurado na linha ORIGINAL (a remoção de adjetivos desloca posições)
            raiz = m.group(0).split()[0][:6]               # "balanc", "demons"
            original = linha.texto.strip()
            pos = sem_acento(original).find(raiz)
            antes = original[:pos].strip() if pos > 0 else ""
            if antes and not (re.search(r"[/\-–—:|]$", antes) or antes.isupper()
                              # "Demonstrações dos | Resultados Abrangentes"
                              or re.fullmatch(r"demonstrac(ao|oes) d[oae]s?",
                                              RE_ADJETIVO_TITULO.sub("", sem_acento(antes)).strip())):
                return None
            return tipo
    # Título espaçado ou quebrado ("D E M O N S T R AÇ ÃO", "DEM ONSTRAÇÃO DO RESULTADO DO TRIM ESTRE")
    tc = re.sub(r"\s+", "", t)
    for tipo, padrao in TITULOS:
        m = re.search(padrao.replace(" ", "").replace(r"\b", ""), tc)
        if m and m.start() <= 20:
            return tipo
    return None


# ==============================================================================
# CABEÇALHO E COLUNAS
# ==============================================================================
@dataclass
class Coluna:
    x0: float
    x1: float
    texto: str
    ano: int | None = None
    mes: int | None = None
    dia: int | None = None
    meses: int | None = None       # duração do período (fluxos)
    acumulado: bool = False
    rotulo: str = ""
    meses_faixa: int | None = None  # período lido de "01/07/2023 a 30/09/2023" na própria linha

    @property
    def centro(self):
        return (self.x0 + self.x1) / 2


def interpretar_data(txt: str):
    t = sem_acento(txt).strip("(),;")
    m = RE_DATA.match(t)
    if m:
        ano = int(m.group(3))
        return (ano + 2000 if ano < 100 else ano), int(m.group(2)), int(m.group(1))
    m = RE_DATA_MES.match(t)      # "30/jun/23"
    if m:
        ano = int(m.group(3))
        return (ano + 2000 if ano < 100 else ano), MESES[m.group(2)], int(m.group(1))
    m = RE_MESANO_NUM.match(t)    # "06/2023"
    if m and 1 <= int(m.group(1)) <= 12:
        return int(m.group(2)), int(m.group(1)), None
    m = RE_MESANO.match(t)
    if m:
        ano = int(m.group(2))
        ano = ano + 2000 if ano < 100 else ano
        return ano, MESES[m.group(1)], None
    m = RE_TRIANO.match(t)
    if m:
        return int(m.group(3)), None, None
    if RE_ANO.match(t):
        return int(t), None, None
    return None


def linha_cabecalho(linha: Linha, ano_ref: int | None = None):
    """Colunas se a linha tiver >= 2 datas/anos; senão None.
    Frases como "...findos em 30 de junho de 2022 e 2021" (subtítulo) não contam.
    Ano truncado ("Mar/202"): completa com o ano de referência ou o anterior,
    o que casar com o prefixo e ainda não estiver na linha."""
    if RE_FRASE_DATA.search(sem_acento(linha.texto)):
        return None
    cols = []
    ps = linha.palavras
    # Datas dentro de uma frase corrida ("FINDO EM 31 DE MARÇO DE 2023, COMPARATIVO
    # COM 2022" — Dataprev) não são colunas: frase = palavras coladas (< 7pt) com
    # >= 2 datas e >= 2 palavras (fora "a"/"até" das faixas "01/04 a 30/06")
    em_frase = set()
    grupo = []
    for i, p in enumerate(ps + [None]):
        if p is not None and (not grupo or p.x0 - ps[grupo[-1]].x1 <= 7):
            grupo.append(i)
            continue
        datas = [k for k in grupo if interpretar_data(ps[k].texto)]
        palavras = [k for k in grupo if re.fullmatch(r"[A-Za-zÀ-ú,]{2,}", ps[k].texto)
                    and sem_acento(ps[k].texto) not in ("a", "ate")]
        if len(datas) >= 2 and len(palavras) >= 2:
            em_frase |= set(grupo)
        grupo = [i] if p is not None else []
    i = 0
    while i < len(ps):
        p = ps[i]
        d = interpretar_data(p.texto) if i not in em_frase else None
        # Faixa "01/07/2023 a 30/09/2023" numa linha só = UMA coluna (data final).
        # A data final tem de ser POSTERIOR: "até 30/09/2022 até 30/09/2021" (NAV) são
        # duas colunas com "até" na frente
        fim_faixa = interpretar_data(ps[i + 2].texto) if i + 2 < len(ps) else None
        if (d and fim_faixa and sem_acento(ps[i + 1].texto) in ("a", "ate")
                and (fim_faixa[0], fim_faixa[1] or 0, fim_faixa[2] or 0) > (d[0], d[1] or 0, d[2] or 0)):
            fim = interpretar_data(ps[i + 2].texto)
            c = Coluna(p.x0, ps[i + 2].x1, ps[i + 2].texto, *fim)
            if fim[0] == d[0] and fim[1] and d[1]:
                c.meses = c.meses_faixa = fim[1] - d[1] + 1
            cols.append(c)
            i += 3
            continue
        if d:
            cols.append(Coluna(p.x0, p.x1, p.texto, *d))
        elif RE_DATA_CORTADA.match(p.texto) and ano_ref:
            cols.append(Coluna(p.x0, p.x1, p.texto))       # completa abaixo
        i += 1
    if len(cols) < 2:
        return None
    for c in cols:
        if c.ano is None:
            prefixo = c.texto[-3:]
            usados = {k.ano for k in cols}
            for cand in (ano_ref, ano_ref - 1):
                if str(cand).startswith(prefixo) and cand not in usados:
                    d = interpretar_data(c.texto + str(cand)[-1])
                    c.ano, c.mes, c.dia = d if d else (cand, None, None)
                    break
    cols = [c for c in cols if c.ano]
    return cols if len(cols) >= 2 else None


def frases(linha: Linha, gap=7.0):
    """Agrupa palavras próximas da linha em frases (texto, x0, x1)."""
    out = []
    for p in linha.palavras:
        if out and p.x0 - out[-1][2] <= gap:
            out[-1] = (out[-1][0] + " " + p.texto, out[-1][1], p.x1)
        else:
            out.append((p.texto, p.x0, p.x1))
    return out


def inferir_periodos(cols: list, zona: list):
    """Preenche meses/acumulado de cada coluna a partir do texto do cabeçalho.
    Frases que começam na área dos nomes de conta (títulos, subtítulos) não
    contam — só o texto que está sobre as colunas."""
    inicio_colunas = min(c.x0 for c in cols) - 40
    for c in cols:
        c.meses, c.acumulado = c.meses_faixa, False
        textos = []
        for ln in zona:
            for txt, x0, x1 in frases(ln):
                if x0 >= inicio_colunas and x0 - 18 <= c.centro <= x1 + 18:
                    textos.append(sem_acento(txt))
            # data inicial logo acima (ex.: 01/07/2024 a / 30/09/2024; 01/2023 a / 06/2023)
            for p in ln.palavras:
                d = interpretar_data(p.texto)
                if d and d[1] and p.x0 - 12 <= c.centro <= p.x1 + 12 and c.mes and d[1] != c.mes:
                    c.meses = c.mes - d[1] + 1 if d[0] == c.ano else c.meses
        t = " ".join(textos)
        tc = re.sub(r"\s+", "", t)    # texto espaçado letra a letra ("t r i m e s t r e")
        c.rotulo = t
        if re.search(r"tres meses|3 meses|trimestre atual|igual trimestre|\btrimestre\b(?! d[oe] ?exerc)"
                     r"|\btrim\b|\d ?[ºo°] ?tri", t) or re.search(r"tresmeses|trimestreatual|igualtrimestre", tc):
            c.meses = c.meses or 3
        if re.search(r"seis meses|6 meses|semestre", t) or "seismeses" in tc:
            c.meses = 6
        if re.search(r"nove meses|9 meses", t) or "novemeses" in tc:
            c.meses = 9
        if re.search(r"doze meses|12 meses|exercicio findo|anual", t) or "dozemeses" in tc:
            c.meses = 12
        if "acumulad" in tc:
            c.acumulado = True
        # Faixa de meses "Abr-Jun" (3 meses), "Jan-Jun" (6, acumulado do ano) — Petrobras
        m = re.search(r"\b(jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)[a-z]*\.?\s*(?:-|–|/|\ba\b|\bate\b)\s*"
                      r"(jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)[a-z]*\b", t)
        if m and MESES[m.group(2)] >= MESES[m.group(1)]:
            c.meses = MESES[m.group(2)] - MESES[m.group(1)] + 1
            c.acumulado = c.acumulado or MESES[m.group(1)] == 1
        # Período explícito "01/04/2025 a 30/06/2025" — o sinal mais confiável
        datas = re.findall(r"(\d{2})/(\d{2})/(\d{4})", tc)
        if len(datas) >= 2 and datas[0][2] == datas[-1][2]:
            c.meses = int(datas[-1][1]) - int(datas[0][1]) + 1
    # Rótulos de grupo "Controladora | Consolidado" centralizados sobre várias
    # colunas não alcançam as das pontas (ENBPar): com os DOIS rótulos presentes,
    # cada coluna recebe o mais próximo. Com um só, nada (BB: só "Banco Múltiplo").
    # Por frase, não por palavra: o rótulo pode vir espaçado ("co nso lidado" — Caixa)
    grupos = [((x0 + x1) / 2, visao_do_texto(txt)) for ln in zona for txt, x0, x1 in frases(ln)
              if x0 >= inicio_colunas and visao_do_texto(txt)
              and len({visao_do_texto(w) for w in txt.split()} - {None}) <= 1]
    if len({v for _, v in grupos}) >= 2:
        for c in cols:
            if not visao_da_coluna(c):
                v = min(grupos, key=lambda g: abs(g[0] - c.centro))[1]
                c.rotulo = f"{v} {c.rotulo}"


def separar_lados(cab: Linha, cols: list, proximas: list = ()):
    """Balanço lado a lado: datas repetidas → x onde começa o lado direito."""
    chaves = [(c.ano, c.mes, c.dia) for c in cols]
    n = len(cols)
    if (n >= 2 and n % 2 == 0 and chaves[: n // 2] == chaves[n // 2:]
            # Datas repetidas também acontecem em Individual | Consolidado (Caixa,
            # Petrobras): aí NÃO é Ativo | Passivo
            and not any(visao_da_coluna(c) for c in cols)):
        fim_esq, ini_dir = cols[n // 2 - 1].x1, cols[n // 2].x0
        x_cab = next((p.x0 - 2 for p in cab.palavras
                      if fim_esq < p.x0 < ini_dir and re.search(r"[A-Za-zÀ-ú]", p.texto)
                      and sem_acento(p.texto) not in PALAVRAS_NOTA), None)
        # Onde começam os nomes de conta do lado direito — palavras que INICIAM
        # frase (o rodapé "As notas explicativas são parte..." é texto corrido e
        # não conta). Vale o mais à esquerda entre isso e a palavra do cabeçalho:
        # no cabeçalho pode estar o "de" de "31 de março de 2022" (Codern 1T2022)
        inicios = []
        for ln in proximas[:40]:
            ant = None
            for p in ln.palavras:
                if ((ant is None or p.x0 - ant.x1 > 15) and fim_esq + 5 < p.x0 < ini_dir
                        and re.search(r"[A-Za-zÀ-ú]{2,}", p.texto)):
                    inicios.append(p.x0)
                ant = p
        x_rot = min(inicios) - 2 if len(inicios) >= 3 else None
        candidatos = [x for x in (x_cab, x_rot) if x is not None]
        return min(candidatos) if candidatos else (fim_esq + ini_dir) / 2
    # Lados com colunas diferentes: a palavra "Passivo" com colunas dos dois lados
    for p in cab.palavras:
        if sem_acento(p.texto).startswith("passivo") \
                and any(c.x1 < p.x0 for c in cols) and any(c.x0 > p.x1 for c in cols):
            return p.x0 - 2
    return None


def desdobrar_grupos(cols: list, proximas: list, zona: list, x_nota: float | None) -> list | None:
    """Ano centralizado sobre um GRUPO de colunas sem data própria (Emgea:
            2023                          2022
     2º trimestre | Acumulado junho   2º trimestre | Acumulado junho).
    Se os números formam exatamente k grupos por ano (k >= 2) e cada ano está
    sobre os seus k grupos, cada grupo vira uma coluna com o ano do grupo e o
    período lido dos rótulos logo abaixo. Senão, None."""
    sub = []
    for ln in proximas:
        if any(RE_NUM_BR.fullmatch(p.texto) for p in ln.palavras):
            break
        if tipo_titulo(ln) or linha_cabecalho(ln):
            return None
        sub.append(ln)
    if not sub:
        return None
    centros = sorted(centros_numericos(cols, proximas, x_nota))
    k = len(centros) // len(cols)
    if k < 2 or len(centros) != k * len(cols):
        return None
    novas, visao_pai = [], []
    for j, c in enumerate(cols):
        grupo = centros[j * k:(j + 1) * k]
        if not (grupo[0] - 60 <= c.centro <= grupo[-1] + 10):
            return None
        novas += [Coluna(xb - 40, xb, c.texto, c.ano, c.mes, c.dia) for xb in grupo]
        visao_pai += [visao_da_coluna(c)] * k
    inferir_periodos(novas, zona + sub)
    # Visão (Consolidado | Controladora) vem da coluna de ano de onde o grupo saiu:
    # o rótulo nem sempre fica centrado sobre o grupo (Petrobras 2T2024)
    for c, v in zip(novas, visao_pai):
        if v:
            c.rotulo = v + " " + re.sub(r"consolidad\w*|individua\w*|controladora|banco ?multiplo", "", c.rotulo)
    return novas


def centros_numericos(cols: list, proximas: list, x_nota: float | None) -> list:
    """Bordas direitas (x1) dos grupos de números alinhados nas linhas de dados."""
    bordas = []
    for ln in proximas:
        if tipo_titulo(ln) or linha_cabecalho(ln):
            break
        for p in ln.palavras:
            if re.match(r"^\(?-?\d{1,3}(\.\d{3})+(,\d+)?\)?$", p.texto):   # traços não formam coluna
                bordas.append(p.x1)
    bordas.sort()
    grupos = []
    for x in bordas:
        if grupos and x - grupos[-1][-1] <= 12:
            grupos[-1].append(x)
        else:
            grupos.append([x])
    centros = []
    for g in grupos:
        xb = sorted(g)[len(g) // 2]
        if len(g) < 3 or (x_nota is not None and abs(xb - x_nota) < 25):
            continue
        if cols and xb < min(c.x0 for c in cols) - 60:
            continue      # longe à esquerda: nota explicativa, não valor
        centros.append(xb)
    return centros


ROTULO_COLUNA_UNICA = "coluna única sem cabeçalho de período"


def coluna_unica(proximas: list, zona: list, ano: int, tri: int, dem: str) -> list | None:
    """Demonstrativo com UMA coluna e sem cabeçalho de datas (ENBPar 1T2022, 1º
    trimestre da empresa: "NOTA 31/03/2022" ou nada). Só vale se os números
    formam exatamente um grupo alinhado. Data: a escrita acima da coluna, se
    houver; senão o período de referência (fica em 'alerta')."""
    centros = centros_numericos([], proximas, None)
    if len(centros) != 1:
        return None
    xb = centros[0]
    mes, dia = FIM_TRIMESTRE[tri]
    c = Coluna(xb - 40, xb, "(coluna única)", ano, mes, dia, rotulo=ROTULO_COLUNA_UNICA)
    for ln in zona:
        for p in ln.palavras:
            d = interpretar_data(p.texto)
            if d and d[1] and p.x1 > xb - 60 and p.x0 < xb + 10:
                c.texto, c.rotulo = p.texto, ""
                c.ano, c.mes, c.dia = d
    if dem != "BP" and c.ano == ano and c.mes == mes:
        c.meses = 3 * tri
    return [c]


def completar_colunas(cols: list, proximas: list, x_nota: float | None) -> list:
    """Acrescenta colunas sem título onde os números se alinham sem cabeçalho.

    Ex.: Infraero 3T2023 — a coluna "9 meses 2022" não tem data no cabeçalho;
    sem isso, os números dela caíam na coluna vizinha e a sobrescreviam."""
    centros = centros_numericos(cols, proximas, x_nota)
    # Casa cada grupo de números com um cabeçalho (1 para 1, o mais próximo
    # primeiro). Cabeçalho alinhado à esquerda e número à direita é comum.
    pares = sorted((min(abs(xb - c.x1), abs(xb - c.centro)), gi, ci)
                   for gi, xb in enumerate(centros) for ci, c in enumerate(cols))
    usados_g, usados_c = set(), set()
    for d, gi, ci in pares:
        if d <= 60 and gi not in usados_g and ci not in usados_c:
            usados_g.add(gi)
            usados_c.add(ci)
    # Sobra vira coluna sem título só se estiver longe de todo cabeçalho — PDFs
    # irregulares (Infraero 1T2022) deslocam números da mesma coluna em até ~40pt
    novas = [Coluna(xb - 40, xb, "?", rotulo="coluna sem cabeçalho")
             for gi, xb in enumerate(centros) if gi not in usados_g
             and min(abs(xb - c.x1) for c in cols) > 45]
    return sorted(cols + novas, key=lambda c: c.x0) if novas else cols


# ==============================================================================
# ESCOLHA DA COLUNA DE REFERÊNCIA
# ==============================================================================
def visao_do_texto(texto: str) -> str | None:
    t = re.sub(r"\s+", "", sem_acento(texto))
    if "consolidad" in t:
        return "consolidado"
    if re.search(r"individual|controladora|bancomultiplo", t):
        return "individual"
    return None


def visao_da_coluna(c: Coluna) -> str | None:
    return visao_do_texto(c.rotulo)


def candidatas(cols: list, ano: int, cfg: dict) -> list:
    """Colunas do ano de referência, na visão preferida (padrão: consolidado —
    convenção da transcrição manual; ajustável por empresa em config)."""
    do_ano = [i for i, c in enumerate(cols) if c.ano == ano]
    preferida = cfg.get("visao", "consolidado")
    filtradas = [i for i in do_ano if visao_da_coluna(cols[i]) == preferida]
    if filtradas:
        return filtradas
    # Só a outra visão está escrita (BB: "Banco Múltiplo" rotulado, consolidado não):
    # exclui as colunas da visão rejeitada
    sem_rejeitada = [i for i in do_ano if visao_da_coluna(cols[i]) is None]
    return sem_rejeitada or do_ano


def escolher_coluna(cols: list, dem: str, ano: int, tri: int, cfg: dict) -> int | None:
    fixa = cfg.get("coluna", {}).get(dem)
    if isinstance(fixa, int) and fixa < len(cols):
        return fixa
    mes_fim, dia_fim = FIM_TRIMESTRE[tri]
    do_ano = candidatas(cols, ano, cfg)
    if not do_ano:
        return None
    if dem == "BP":
        for criterio in ((mes_fim,), (None,)):      # data exata antes de "só o ano"
            for i in do_ano:
                if cols[i].mes in criterio:
                    return i
        return do_ano[0]
    ytd = 3 * tri
    for i in do_ano:
        if cols[i].meses == ytd or (cols[i].acumulado and cols[i].meses in (None, ytd)):
            return i
    if tri == 1 or len(do_ano) == 1:
        return do_ano[0]
    # Ex.: "Jun./2022" (sem período escrito) ao lado de "2º Trim./2022" (3 meses):
    # a coluna sem período, quando é a única, é o acumulado.
    sem_info = [i for i in do_ano if cols[i].meses is None]
    if len(sem_info) == 1:
        return sem_info[0]
    return None   # ambíguo — definir em config_empresas.json


# ==============================================================================
# LEITURA DAS LINHAS DE DADOS
# ==============================================================================
def ler_lado(palavras: list, cols: list, x_nota: float | None):
    """Separa rótulo, nota e valores (por coluna) das palavras de um lado."""
    if not cols:
        return "", None, {}, None
    largura = max(c.x1 - c.x0 for c in cols)
    primeira = min(c.x0 for c in cols)
    rotulo, nota, valores = [], [], {}
    dist_valor = {}     # distância de cada valor à sua coluna
    alerta = None
    # Texto à direita de um traço = o traço faz parte do nome ("Infraero - Empresa...")
    x_ult_texto = max((p.x0 for p in palavras if re.search(r"[A-Za-zÀ-ú]{2,}", p.texto)), default=-1)
    for p in palavras:
        # "PATRIMÔNIO LÍQUIDO - Nota 10": número logo depois de "Nota" é a nota
        if rotulo and sem_acento(rotulo[-1]).strip("(-–:") in PALAVRAS_NOTA and RE_NOTA.match(p.texto):
            nota.append(p.texto)
            continue
        eh_num = RE_VALOR.match(p.texto) or (RE_TRACO.match(p.texto) and p.x0 > x_ult_texto)
        if eh_num:
            dist = [(min(abs(p.x1 - c.x1), abs(p.centro - c.centro)), i) for i, c in enumerate(cols)]
            d, i = min(dist)
            perto_nota = x_nota is not None and abs(p.centro - x_nota) < abs(p.centro - cols[i].centro)
            if not perto_nota and d <= max(largura * 1.6, 32) and p.x1 > primeira - largura:
                if i in valores:
                    anterior = valores[i][0]
                    if RE_NUM_BR.fullmatch(anterior):
                        # Dois valores na mesma coluna: fica o mais alinhado com ela
                        # (Dataprev: coluna "%" sem data ao lado do valor). Empatados
                        # (número corrigido desenhado sobre o antigo): o último, com alerta
                        if d > dist_valor[i] + 3:
                            continue
                        if d >= dist_valor[i] - 3:
                            alerta = f"dois valores na mesma coluna: {anterior} e {p.texto}"
                    else:
                        nota.append(anterior)   # o anterior era nota explicativa
                valores[i] = (p.texto, para_numero(p.texto))
                dist_valor[i] = d
                continue
            if RE_NOTA.match(p.texto) or perto_nota:
                nota.append(p.texto)
                continue
        elif rotulo and (RE_NOTA.match(p.texto) or re.match(r"^\d{1,2}(\.\d{1,2})+$", p.texto)):
            nota.append(p.texto)   # ex.: "19.1", "10.2.2" depois do nome da conta
            continue
        if sem_acento(p.texto) == "e" and nota:
            nota.append("e")
            continue
        rotulo.append(p.texto)
    r = re.sub(r"(\s*\.){3,}\s*$", "", " ".join(rotulo)).strip()
    return r, (" ".join(nota) or None), valores, alerta


def ler_pdf(caminho: str | Path, ano: int, trimestre: int, empresa: str = "",
            debug: bool = False) -> pd.DataFrame:
    cfg = {}
    if ARQ_CONFIG.exists():
        cfg = json.loads(ARQ_CONFIG.read_text(encoding="utf-8")).get(empresa, {})
    caminho = Path(caminho)
    registros = []
    with pdfplumber.open(str(caminho)) as pdf:
        secao = None          # tipo do demonstrativo aberto
        unidade_doc = unidade_dem = None
        coletou = False
        # colunas valem até aparecer outro cabeçalho — inclusive na página
        # seguinte, quando o demonstrativo continua sem repetir o cabeçalho
        cols, x_lado, x_nota = None, None, None
        dados_apos_cab = False
        # Cada abertura de demonstrativo é um "bloco"; no fim fica o bloco mais
        # completo de cada tipo (o 1º costuma ser um resumo no relatório da
        # administração — Petrobras, BASA)
        bloco, titulo_bloco, visao_bloco = 0, "", None

        def abrir_bloco(titulo: str):
            nonlocal bloco, titulo_bloco, visao_bloco
            bloco += 1
            titulo_bloco = titulo
            visao_bloco = visao_do_texto(titulo)

        for num, pg in enumerate(pdf.pages, start=1):
            linhas = linhas_da_pagina(endireitar(pdf, pg), num)
            # Página de texto corrido (notas explicativas, relatório da administração):
            # fecha a seção aberta e não é lida
            prosa = sum(1 for ln in linhas if len(ln.palavras) >= 12
                        and not any(RE_NUM_BR.fullmatch(p.texto) for p in ln.palavras))
            com_numeros = sum(1 for ln in linhas if any(RE_NUM_BR.fullmatch(p.texto) for p in ln.palavras))
            tem_titulo = any(tipo_titulo(ln) for ln in linhas[:15])
            if prosa >= 6 and prosa > com_numeros and not tem_titulo:
                secao, cols = None, None
                if debug:
                    print(f"[pág {num}] texto corrido — ignorada")
                continue
            # Página sem título continuando um demonstrativo: o conteúdo é de outro?
            if not tem_titulo and secao in NOME_DEM:
                sig = assinatura_conteudo("\n".join(ln.texto for ln in linhas))
                if sig and sig != secao:
                    abrir_bloco(f"(sem título; conteúdo de {sig})")
                    secao, cols, x_lado, x_nota, dados_apos_cab = sig, None, None, None, False
                    if debug:
                        print(f"[pág {num}] sem título; conteúdo de {sig}")
            zona = []          # linhas acima do cabeçalho nesta página
            for idx, ln in enumerate(linhas):
                t = sem_acento(ln.texto)
                if coletou and RE_INICIO_NOTAS.match(t.strip()):
                    secao = "FIM"
                    break
                # linha curta ou "(Em milhares de reais)" no fim de um subtítulo longo (ENBPar)
                if (len(ln.palavras) < 15 or RE_UNIDADE_PARENTESE.search(t)) and not RE_UNIDADE_IGNORAR.search(t):
                    for u, padrao in RE_UNIDADE:
                        if re.search(padrao, t):
                            # a unidade dita numa página de demonstrativo vale mais
                            # que a do relatório da administração ou do sumário
                            if secao in NOME_DEM or tipo_titulo(ln):
                                unidade_dem = unidade_dem or u
                            unidade_doc = unidade_doc or u
                            break
                tipo = tipo_titulo(ln)
                if tipo:
                    v_tit = visao_do_texto(ln.texto)
                    # Mesmo demonstrativo repetido ("Balanço - Passivo") continua o bloco;
                    # muda de bloco se mudar o tipo ou a visão (Controladora → Consolidado)
                    if tipo != secao or (v_tit and visao_bloco and v_tit != visao_bloco):
                        cols, x_lado, x_nota, dados_apos_cab = None, None, None, False
                        abrir_bloco(ln.texto)
                        zona = [ln]
                    else:
                        # Título repetido do mesmo bloco: mantém o que veio antes
                        # ("Controladora | Consolidado", "(6 meses) | (3 meses)" — ENBPar)
                        zona.append(ln)
                    secao = tipo
                    if debug:
                        print(f"[pág {num}] título {tipo} (bloco {bloco}): {ln.texto[:90]}")
                    # Título e cabeçalho na mesma linha ("BALANÇO PATRIMONIAL – ATIVO Notas
                    # 30/06/2023 31/12/2022", Finep): segue para ler as colunas
                    if not (secao in NOME_DEM and linha_cabecalho(ln, ano)):
                        continue
                    zona = []
                if secao not in NOME_DEM:
                    continue
                novo_cab = linha_cabecalho(ln, ano)
                if novo_cab and not any(RE_VALOR.match(p.texto) and len(p.texto) > 4 and not interpretar_data(p.texto)
                                        for p in ln.palavras):
                    if cols and not dados_apos_cab:
                        # Cabeçalho "em degraus": colunas de 6 meses numa linha e de
                        # 3 meses noutra. Junta; quando se sobrepõem, vale a mais recente
                        # (data final abaixo da data inicial).
                        mantidas = [c for c in cols
                                    if all(c.x1 < n.x0 - 2 or c.x0 > n.x1 + 2 for n in novo_cab)]
                        novo_cab = sorted(mantidas + novo_cab, key=lambda c: c.x0)
                    visoes_ant = [visao_da_coluna(c) for c in cols] if cols else []
                    cols = novo_cab
                    dados_apos_cab = False
                    inferir_periodos(cols, zona + [ln])
                    # Página seguinte do mesmo demonstrativo sem "Controladora | Consolidado"
                    # no cabeçalho (ENBPar, passivo): herda a visão das colunas anteriores
                    if (len(visoes_ant) == len(cols) and any(visoes_ant)
                            and not any(visao_da_coluna(c) for c in cols)):
                        for c, v in zip(cols, visoes_ant):
                            if v:
                                c.rotulo = f"{v} {c.rotulo}"
                    x_lado = separar_lados(ln, cols, linhas[idx + 1: idx + 41]) if secao == "BP" else None
                    x_nota = next((p.centro for p in ln.palavras if sem_acento(p.texto) in PALAVRAS_NOTA), x_nota)
                    if not x_lado:
                        prox = linhas[idx + 1: idx + 45]
                        cols = (desdobrar_grupos(cols, prox, zona + [ln], x_nota)
                                or completar_colunas(cols, prox, x_nota))
                    zona.append(ln)
                    if debug:
                        i_dbg = escolher_coluna(cols, secao, ano, trimestre, cfg)
                        print(f"[pág {num}] cabeçalho {secao} lado={x_lado} nota={x_nota} escolhida={i_dbg}")
                        for c in cols:
                            print(f"      {c.texto:>12} ano={c.ano} mes={c.mes} meses={c.meses} "
                                  f"acum={c.acumulado} x={c.x0:.0f}-{c.x1:.0f} | {c.rotulo[:70]}")
                    continue
                if cols is None and any(RE_NUM_BR.fullmatch(p.texto) for p in ln.palavras):
                    cols = coluna_unica(linhas[idx: idx + 45], zona, ano, trimestre, secao)
                    if cols:
                        x_lado, dados_apos_cab = None, False
                        if debug:
                            print(f"[pág {num}] {secao} sem cabeçalho: coluna única {cols[0].texto} x1={cols[0].x1:.0f}")
                if cols is None:
                    zona.append(ln)
                    continue
                # período escrito logo abaixo do cabeçalho ("Reapresentado", "Acumulado"...)
                lados = [("", ln.palavras, cols)]
                if x_lado:
                    esq = [c for c in cols if c.x1 <= x_lado]
                    dir_ = [c for c in cols if c.x0 >= x_lado]
                    lados = [("Ativo", [p for p in ln.palavras if p.x0 < x_lado], esq),
                             ("Passivo", [p for p in ln.palavras if p.x0 >= x_lado], dir_)]
                for lado, palavras, cs in lados:
                    if not palavras:
                        continue
                    rot, nota, vals, alerta = ler_lado(palavras, cs, x_nota)
                    if not vals and not rot:
                        continue
                    i_ref = escolher_coluna(cs, secao, ano, trimestre, cfg)
                    v_ref = vals.get(i_ref, (None, None))[1] if i_ref is not None else None
                    cands = candidatas(cs, ano, cfg) if i_ref is None else []
                    registros.append({
                        "arquivo": caminho.name, "pagina": num, "demonstrativo": NOME_DEM[secao],
                        "lado": lado or None, "top": round(ln.top, 1), "rubrica_nome": rot, "nota": nota,
                        "valor": v_ref, "tem_valor": bool(vals),
                        "coluna_ref": (f"{cs[i_ref].texto} {cs[i_ref].rotulo}".strip() if i_ref is not None else None),
                        "colunas_json": json.dumps({cs[i].texto + f"#{i}": v[1] for i, v in vals.items()},
                                                   ensure_ascii=False),
                        "alerta": alerta or (ROTULO_COLUNA_UNICA if i_ref is not None
                                             and cs[i_ref].rotulo == ROTULO_COLUNA_UNICA else None),
                        "colunas_desc": json.dumps(
                            [f"{c.texto}|{c.ano}|{c.meses}|{'acum' if c.acumulado else ''}|{c.rotulo[:60]}"
                             for c in cs], ensure_ascii=False),
                        "candidatas": json.dumps(cands),
                        "bloco": bloco, "titulo_bloco": titulo_bloco,
                    })
                    if vals:
                        coletou = True
                        dados_apos_cab = True
            if secao == "FIM":
                break
    df = pd.DataFrame(registros)
    if df.empty:
        return df
    df.insert(0, "empresa", empresa)
    df.insert(1, "ano", ano)
    df.insert(2, "trimestre", trimestre)
    df["unidade"] = unidade_dem or unidade_doc or "mil"
    # Ordem de leitura: Balanço — lado Ativo antes do Passivo na mesma página
    df["_lado"] = df["lado"].map({"Ativo": 0, "Passivo": 1}).fillna(0)
    df = df.sort_values(["pagina", "_lado", "top"], kind="stable").drop(columns="_lado")
    # Rótulos sem valor fora do miolo (cabeçalhos de página, rodapés) saem
    lixo = df["rubrica_nome"].map(sem_acento).str.contains(
        r"notas explicativas|cnpj|as notas|parte integrante|demonstracoes contabeis|^\d+$|^pagina"
        r"|^notas?\b|reclassificad|reapresentad|^\(?em (?:r\$ )?(?:milhares|mil|reais)", regex=True)
    df = df[~(lixo & ~df["tem_valor"])]
    df = juntar_rotulos_partidos(df.reset_index(drop=True))
    df = desempatar_colunas(df)
    df = escolher_blocos(df, cfg)
    return df.reset_index(drop=True)


def escolher_blocos(df: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Um bloco por demonstrativo: o mais completo (mais linhas com valor).
    Blocos com tamanho parecido (>= 70% do maior): prefere a visão configurada
    (padrão consolidado) pelo título; senão, o maior."""
    preferida = cfg.get("visao", "consolidado")
    # Tabelas das notas com muitas colunas (resultado por segmento — Petrobras)
    # não são o demonstrativo
    ncols = df["colunas_desc"].map(lambda s: sum(1 for c in json.loads(s) if not c.startswith("?|")))
    # (ENBPar tem DRE legítima com 8: Controladora|Consolidado × 6m|3m × 2 anos)
    larga = df.assign(_n=ncols).groupby("bloco")["_n"].median() > 8
    segmento = df.groupby("bloco")["titulo_bloco"].first().map(lambda t: "segment" in sem_acento(t))
    excluir = set(larga[larga].index) | set(segmento[segmento].index)
    if excluir and not df["bloco"].isin(excluir).all():
        df = df[~df["bloco"].isin(excluir)]
    def melhor(g: pd.DataFrame):
        """1) só concorrem blocos de até 4 páginas — tabelas das notas se estendem
        por muitas páginas (ECT DVA: 6; BNDES DRE: 18);
        2) entre blocos de tamanho parecido, a visão preferida pelo título
        (Petrobras: "DFs Individuais" × "DFs Consolidadas");
        3) senão, o PRIMEIRO bloco com tamanho razoável — o demonstrativo vem
        antes das notas."""
        st = g.groupby("bloco").agg(n=("valor", "count"), npag=("pagina", "nunique"),
                                    pag=("pagina", "min"), tit=("titulo_bloco", "first"))
        st = st[st["n"] > 0]
        if st.empty:
            return None
        eleg = st[st["npag"] <= 4]
        if eleg.empty:
            eleg = st
        nmax = eleg["n"].max()
        similares = eleg[eleg["n"] >= 0.7 * nmax]
        pref = similares[similares["tit"].map(visao_do_texto) == preferida]
        if not pref.empty:
            return int(pref["pag"].idxmin())
        grandes = eleg[eleg["n"] >= 0.35 * nmax]
        return int(grandes["pag"].idxmin())

    manter = []
    for dem, g in df.groupby("demonstrativo"):
        if dem == "Balanço":
            # Ativo e Passivo em blocos separados (BASA): um de cada lado
            lado_tit = g["titulo_bloco"].map(lambda t: "passivo" if "passivo" in sem_acento(t)
                                             else ("ativo" if "ativo" in sem_acento(t) else ""))
            if {"ativo", "passivo"} <= set(lado_tit):
                manter += [b for b in (melhor(g[lado_tit == "ativo"]), melhor(g[lado_tit == "passivo"]))
                           if b is not None]
                continue
        b = melhor(g)
        if b is not None:
            manter.append(b)
    return df[df["bloco"].isin(manter)]


def desempatar_colunas(df: pd.DataFrame) -> pd.DataFrame:
    """Colunas do ano sem período identificável (ex.: Dataprev "30/06/2023" e
    "2023"): escolhe a de maior soma absoluta no bloco — o acumulado do ano
    supera o trimestre isolado nas contas de fluxo. Fica registrado em 'alerta'."""
    amb = df["valor"].isna() & df["tem_valor"] & (df["candidatas"].map(lambda s: len(json.loads(s)) >= 2))
    if not amb.any():
        return df
    chaves = ["pagina", "demonstrativo", "lado", "colunas_desc"]
    for _, g in df[amb].groupby(chaves, dropna=False):
        cands = json.loads(g["candidatas"].iloc[0])
        somas = {i: 0.0 for i in cands}
        por_linha = []
        for js in g["colunas_json"]:
            vals = {int(k.split("#")[1]): v for k, v in json.loads(js).items()}
            por_linha.append(vals)
            for i in cands:
                somas[i] += abs(vals.get(i) or 0)
        melhor = max(somas, key=somas.get)
        desc = json.loads(g["colunas_desc"].iloc[0])
        for idx, vals in zip(g.index, por_linha):
            df.at[idx, "valor"] = vals.get(melhor)
            df.at[idx, "coluna_ref"] = desc[melhor] if melhor < len(desc) else str(melhor)
            df.at[idx, "alerta"] = "coluna escolhida pela maior soma (período não identificado no cabeçalho)"
    return df


def juntar_rotulos_partidos(df: pd.DataFrame) -> pd.DataFrame:
    """Nome de conta em duas linhas com o valor no meio:
        "Correção monetária do adiantamento p/aumento de Capital"   (sem valor)
                                               17.402    53.785     (sem nome)
        "social"                                                    (sem valor)
    → uma linha só. Só junta linhas vizinhas (< 10pt) do mesmo demonstrativo/lado."""
    apagar = set()
    for i in df.index[(df["rubrica_nome"] == "") & df["tem_valor"]]:
        partes = []
        for j, depois in ((i - 1, False), (i + 1, True)):
            if j not in df.index or j in apagar:
                continue
            v = df.loc[j]
            if (not v["tem_valor"] and v["rubrica_nome"] and v["pagina"] == df.at[i, "pagina"]
                    and v["demonstrativo"] == df.at[i, "demonstrativo"] and v["lado"] == df.at[i, "lado"]
                    and abs(v["top"] - df.at[i, "top"]) < 10):
                partes.append((depois, v["rubrica_nome"]))
                apagar.add(j)
        if partes:
            df.at[i, "rubrica_nome"] = " ".join(t for _, t in sorted(partes))
    return df.drop(index=list(apagar))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Lê demonstrativos de um PDF de estatal.")
    ap.add_argument("pdf")
    ap.add_argument("--ano", type=int, required=True)
    ap.add_argument("--trimestre", type=int, required=True)
    ap.add_argument("--empresa", default="")
    ap.add_argument("--saida")
    a = ap.parse_args()
    out = ler_pdf(a.pdf, a.ano, a.trimestre, a.empresa)
    if a.saida:
        out.to_csv(a.saida, sep=";", index=False, encoding="utf-8-sig")
        print(f"{len(out)} linhas → {a.saida}")
    else:
        with pd.option_context("display.width", 220, "display.max_rows", 400, "display.max_colwidth", 60):
            print(out[["pagina", "demonstrativo", "lado", "rubrica_nome", "nota", "valor", "coluna_ref"]])
