"""
Coletor das demonstrações contábeis das estatais
================================================
Lê o catálogo (fontes.py), lista os documentos que cada empresa publicou,
identifica ano e trimestre, escolhe o PDF das demonstrações e salva na
estrutura que o leitor usa:

    contas_contábeis_pdf/<grupo>/<pasta>/<ano>/{tri}tri_{ano}.pdf   (1º a 3º tri)
                                              anual_{ano}.pdf       (4º tri / anual)

Nada é sobrescrito. Se o trimestre já existe e o conteúdo baixado é outro,
o novo vai para {tri}tri_{ano}_v2.pdf (v3, ...) e o relatório avisa — é por
aí que aparecem as reapresentações. Todo arquivo gravado fica registrado em
manifesto_coleta.csv (url, título, data de publicação, sha256, ...), e a
próxima coleta não baixa de novo o que não mudou.

Companhias abertas (estratégia 'cvm'): baixa ITR/DFP da CVM e grava as linhas
da empresa em <pasta>/<ano>/cvm_{tri}tri_{ano}.csv (cvm_anual_{ano}.csv).

Roda localmente (sites do governo costumam bloquear IPs de nuvem).

Uso:
    python coletar.py                        # todas, ano atual e anterior
    python coletar.py NAV CMB --anos 2026    # só essas empresas / anos
    python coletar.py --simular [-v]         # lista o que baixaria (-v: todos os links)
    python coletar.py --conferir             # baixa e compara com o que já existe, sem gravar
"""
from __future__ import annotations

import argparse
import hashlib
import html
import io
import re
import ssl
import sys
import tempfile
import threading
import time
import unicodedata
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import pandas as pd
import requests
import urllib3
from requests.adapters import HTTPAdapter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fontes import FONTES  # noqa: E402

RAIZ = Path(r"U:\NovaRede_IFI\Dados\Desenvolvimento\EmpresasEstatais\contas_contábeis_pdf")
MANIFESTO = "manifesto_coleta.csv"
LINKS_MANUAIS = "links_manuais.csv"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
TIMEOUT = (30, 180)
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# ── Texto e período ─────────────────────────────────────────────────────────

def norm(s: str) -> str:
    """minúsculo, sem acento, 'º/°/ª' → 'o/a', '2deg' (slug de '2°') → '2o'."""
    s = (s or "").replace("º", "o").replace("°", "o").replace("ª", "a")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"(\d)deg(?=[\W_]|$)", r"\1o", s)
    return re.sub(r"\s+", " ", s).strip()


MES_TRI = {"marco": 1, "junho": 2, "setembro": 3, "dezembro": 4}
ORDINAL = {"primeiro": 1, "segundo": 2, "terceiro": 3, "quarto": 4}
# 31.03.2025 / 30_06_2026 / 30-09-25
RE_DATA = re.compile(r"(?<!\d)(31|30)\s?[./_\- ]\s?(0?3|0?6|0?9|12)\s?[./_\- ]\s?(20\d\d|\d\d)(?!\d)")
RE_DATA_EXT = re.compile(r"(?<!\d)(31|30) de (marco|junho|setembro|dezembro) de (20\d\d)")
RE_MES_ANO = re.compile(r"(?<![a-z])(marco|junho|setembro|dezembro)[\s_\-/]*(?:de\s*)?(20\d\d|\d\d)(?!\d)")
RE_MM_AAAA = re.compile(r"(?<!\d[._/-])(?<!\d)(03|06|09|12)[._/-](20\d\d)(?!\d)")       # 03.2026
# 1º trimestre de 2025 / 1o-trim / 1_trim2026 / 2T26 / 1Q2026 / 1ª ITR 2026
RE_TRI = re.compile(r"(?<![a-z\d])0?([1-4])[\s_\-]?[oa]?[\s_\-]?(?:trimestre|trim|tri|t|q|itr)(?![a-z])"
                    r"[\s_\-.]*(?:de[\s_\-]+)?(20\d\d|\d\d)?(?!\d)")
RE_TRI_ORD = re.compile(r"(primeiro|segundo|terceiro|quarto)[\s_\-]+trimestre(?:[\s_\-]+de)?[\s_\-]*(20\d\d)?")
RE_ANUAL = re.compile(r"(?<![a-z])anua(l|is)(?![a-z])|exercicio (social )?(findo|encerrado)|(?<![a-z])dfp(?![a-z])|"
                      r"exercicio( social)?( de)?[\s_\-]*20\d\d")
RE_ANO = re.compile(r"(?<!\d)(20[0-4]\d)(?!\d)")
RE_EXERCICIO = re.compile(r"exercicio( de)? 20\d\d")


def _ano(s: str) -> int:
    a = int(s)
    return a + 2000 if a < 100 else a


def periodo_de(texto: str) -> tuple[int | None, int | None]:
    """(ano, trimestre) escritos num texto; trimestre 4 = anual."""
    # "(publicado em 06/2024)" é data de publicação, não período (SGB)
    t = re.sub(r"publicad[oa]s? em \d{1,2}/(\d{1,2}/)?20\d\d", " ", norm(texto))
    # Ordem: data de fim de trimestre > trimestre escrito > mês por extenso.
    # (CDRJ: "1º Trimestre - ... previsão para as reuniões de junho/2025")
    if m := RE_DATA.search(t):
        return _ano(m[3]), int(m[2]) // 3
    if m := RE_DATA_EXT.search(t):
        return int(m[3]), MES_TRI[m[2]]
    a = RE_ANO.search(t)
    solto = int(a[1]) if a else None
    if m := RE_TRI.search(t):
        # "2022-1o-trimestre-10-05-2023": o "10" é dia, não ano — com ano de 4
        # dígitos no texto, o de 2 dígitos só vale se for o mesmo
        a2 = _ano(m[2]) if m[2] else None
        if a2 and len(m[2]) == 2 and solto and a2 != solto:
            a2 = solto
        return (a2 or solto), int(m[1])
    if m := RE_TRI_ORD.search(t):
        return (int(m[2]) if m[2] else solto), ORDINAL[m[1]]
    if m := RE_MES_ANO.search(t):
        return _ano(m[2]), MES_TRI[m[1]]
    if m := RE_MM_AAAA.search(t):
        return int(m[2]), int(m[1]) // 3
    if RE_ANUAL.search(t):
        return solto, 4
    return solto, None


def identificar(fontes: list[str]) -> tuple[int | None, int | None]:
    """Período a partir de vários textos, do mais ao menos específico.
    O trimestre vem do primeiro texto que o tiver; o ano, do mesmo texto
    (se tiver) ou do primeiro texto que tiver algum ano."""
    tri = ano = solto = None
    for f in fontes:
        if not f:
            continue
        a, t = periodo_de(str(f))
        if tri is None and t is not None:
            tri, ano = t, a
        if solto is None and a is not None:
            solto = a
        if tri is not None and (ano is not None or solto is not None):
            break
    return (ano if ano is not None else solto), tri


# ── O que é demonstrativo ───────────────────────────────────────────────────

EXT_OUTRO = re.compile(r"\.(docx?|odt|ods|xlsx?|csv|rar|pptx?|jpe?g|png|gif|txt|html?|mp4|mp3)$")
EXCLUIR_SEMPRE = re.compile(
    r"ouvidoria|valor publico|integridade|fonte e uso|press release|transcric|teleconfer|"
    r"fact sheet|cartao corporativo|patrocinio|publicidade|(?<![a-z])diarias|organograma|cartilha|politica de")
EXCLUIR_SEM_DEMONSTRA = re.compile(
    r"apresentac|conselho fiscal|(?<![a-z])(confis|consad|coaud)(?![a-z])|comite de auditoria|"
    r"relatorio (de |da )?(gestao|administracao|sustentab|integrado|integridade)|orcament|balancete|destaques")
DEMONSTRA = re.compile(r"demonstra|(?<![a-z])dfs?(?![a-z])|balanco|contab|(?<![a-z])itrs?(?![a-z])|intermediari")
INCLUIR_PADRAO = re.compile(r"demonstra|(?<![a-z])dfs?(?![a-z])|balanco|contab|financeir|intermedi|"
                            r"(?<![a-z])itrs?(?![a-z])|(?<![a-z])rai(?![a-z])|book|trimestr")
AUDITOR = re.compile(r"relatorio (dos |de |da |do )?auditor|parecer|(?<![a-z])rai(?![a-z])")
SEM_INFO = re.compile(r"^(\W*(pdf|docx?|odt|ods|xlsx?|csv|zip|clique aqui|aqui|download|baixar|acessar|"
                      r"visualizar|abrir|arquivo|link)\W*)+$")


def informativo(txt: str) -> bool:
    t = norm(txt)
    return len(re.sub(r"[^a-z]", "", t)) >= 6 and not SEM_INFO.match(t)


def nome_arquivo(url: str) -> str:
    u = urlparse(url)
    q = parse_qs(u.query)
    if "dn" in q:                                   # Wix: ?dn=<nome original>
        return q["dn"][0]
    if "SourceUrl" in q:                            # SharePoint download.aspx
        return q["SourceUrl"][0].rsplit("/", 1)[-1]
    # Plone (gov.br): .../arquivo.pdf/@@download/file, /@@display-file/file, /view
    p = re.sub(r"/(@@(download|display-file)/file|view)/?$", "", unquote(u.path).replace("\\", "/"))
    return p.rstrip("/").rsplit("/", 1)[-1]


def url_download(url: str) -> str:
    """Link de página para o arquivo em si: '.../x.pdf/view' (Plone clássico) → '.../x.pdf/@@download/file'."""
    url = url.replace("\\", "/")                   # GHC: 'files\\Demonstracoes...pdf'
    if re.search(r"\.\w{2,4}/view/?$", url):
        return re.sub(r"/view/?$", "/@@download/file", url)
    return url


def tipo_link(url: str, nome: str) -> str | None:
    """'pdf' / 'zip' / 'outro' (doc, planilha...) / None (não é arquivo)."""
    n = nome.lower()
    if EXT_OUTRO.search(n) or re.search(r"sharepoint\.com/:[wxp]:", url):
        return "outro"
    if "/documents/" in url and re.search(r"-(docx?|odt|ods|xlsx?|csv)$", n):   # Liferay: nome-pdf
        return "outro"
    if n.endswith(".zip"):
        return "zip"            # EPE: um .zip por trimestre (PDF + planilha + parecer)
    if n.endswith(".pdf") or re.search(r"sharepoint\.com/:b:", url) or \
            ("/documents/" in url and n.endswith("-pdf")):
        return "pdf"
    if re.search(r"@@download|@@display-file|/_files/ugd/|download\.aspx|mzfilemanager|"
                 r"/download/?(\?|$)|getfile", url, re.I):
        return "pdf"            # confirmado no download (%PDF)
    return None


# ── Documento candidato ─────────────────────────────────────────────────────

@dataclass
class Doc:
    empresa: str
    url: str
    descricao: str                       # texto do link / título na fonte
    arquivo: str = ""                    # nome do arquivo
    fontes_periodo: list = field(default_factory=list)
    data: str = ""                       # data de publicação, quando a fonte informa
    ano: int | None = None
    tri: int | None = None
    ordem: int = 0                       # posição na página
    tipo: str = "pdf"
    sessao: requests.Session | None = field(default=None, repr=False, compare=False)
    motivo: str = ""                     # por que foi descartado
    manual: bool = False                 # veio de links_manuais.csv (não passa por filtro)

    def texto(self) -> str:
        """Descrição + nome do arquivo + caminho da URL, para os filtros ('_' e '-' viram espaço)."""
        return re.sub(r"[_\-]+", " ", norm(f"{self.descricao} {self.arquivo} {unquote(urlparse(self.url).path)}"))


def descartar(d: Doc, cfg: dict) -> str:
    """Motivo para descartar o documento ('' = serve)."""
    if d.tipo not in ("pdf", "zip"):
        return "não é PDF"
    desc, tudo = norm(d.descricao), d.texto()
    if EXCLUIR_SEMPRE.search(tudo):
        return "fora do escopo (padrão)"
    if EXCLUIR_SEM_DEMONSTRA.search(desc) and not DEMONSTRA.search(desc):
        return "fora do escopo (padrão)"
    if cfg.get("excluir") and re.search(cfg["excluir"], tudo):
        return "excluído no catálogo"
    if cfg.get("incluir"):
        if not re.search(cfg["incluir"], tudo):
            return "não casa 'incluir'"
    elif not INCLUIR_PADRAO.search(tudo):
        return "não parece demonstrativo"
    return ""


def pontos(d: Doc, cfg: dict) -> int:
    """Preferência entre vários PDFs do mesmo trimestre."""
    desc, tudo = norm(d.descricao), d.texto()
    p = 0
    pref = cfg.get("preferir") or []
    for i, rx in enumerate([pref] if isinstance(pref, str) else pref):
        if re.search(rx, tudo):
            p += 100 - i
    if AUDITOR.search(desc):                       # parecer do auditor sozinho perde
        p -= 5
    if "editavel" in tudo:                         # versão editável só se for a única em PDF
        p -= 4
    # só as notas: "Notas Explicativas - Demonstrações Financeiras da Codevasf" perde;
    # "Demonstrações Contábeis e Notas Explicativas" não
    notas = desc.find("notas explicativas")
    dem = re.search(r"demonstra|balanco|contab|(?<![a-z])dfs?(?![a-z])", desc)
    if notas >= 0 and (not dem or notas < dem.start()):
        p -= 3
    if d.tri == 4 and re.search(r"exercicio|anual", desc):    # o anual completo vence o "4º trimestre"
        p += 2
    return p


# ── HTTP ────────────────────────────────────────────────────────────────────

class TLSAntigo(HTTPAdapter):
    """Servidores que só negociam TLS antigo (ex.: Dataprev)."""
    def init_poolmanager(self, *a, **k):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")
        k["ssl_context"] = ctx
        return super().init_poolmanager(*a, **k)


def nova_sessao(cfg: dict | None = None) -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9"})
    if cfg and cfg.get("tls_antigo"):
        s.mount("https://", TLSAntigo())
        s.verify = False
    return s


def obter(s: requests.Session, url: str, metodo: str = "GET", **kw) -> requests.Response:
    kw.setdefault("timeout", TIMEOUT)
    for tentativa in range(3):
        try:
            try:
                return s.request(metodo, url, **kw)
            except requests.exceptions.SSLError:
                # cadeia de certificado incompleta é comum em sites do governo
                return s.request(metodo, url, **{**kw, "verify": False})
        except (requests.ConnectionError, requests.Timeout):
            if tentativa == 2:
                raise
            time.sleep(5 * (tentativa + 1))     # servidor derrubou a conexão: tenta de novo


def ler_html(s: requests.Session, url: str) -> tuple[str, str]:
    r = obter(s, url)
    r.raise_for_status()
    if not r.encoding or r.encoding.lower() in ("iso-8859-1", "latin-1"):
        try:                                       # servidor não disse o charset
            return r.content.decode("utf-8"), r.url
        except UnicodeDecodeError:
            return r.content.decode("latin-1"), r.url
    return r.text, r.url


# ── Leitura de páginas: cada link com o contexto acima dele ─────────────────

@dataclass
class Link:
    url: str
    texto: str
    rotulo: str      # último texto (fora de link) antes do link
    titulo: str      # último título (h1–h6, strong, cabeçalho de sanfona...)
    secao: str       # último "Exercício de AAAA" / título com ano


class ExtratorLinks(HTMLParser):
    TITULOS = {"h1", "h2", "h3", "h4", "h5", "h6", "strong", "b", "th", "summary",
               "button", "dt", "legend", "caption"}
    IGNORAR = {"script", "style", "noscript", "svg"}

    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base, self.links = base, []
        self.rotulo = self.titulo = self.secao = ""
        self._link = None          # [href, partes]
        self._as = []              # pilha: cada <a> é 'link' ou 'titulo'
        self._pilha = []           # títulos abertos: [tag, partes]
        self._ignorar = 0
        self._botao = None         # tag de botão com onclick="window.open('...pdf')" (CEITEC)

    @staticmethod
    def _limpo(partes) -> str:
        return re.sub(r"\s+", " ", " ".join(partes)).strip()

    def handle_starttag(self, tag, attrs):
        if tag in self.IGNORAR:
            self._ignorar += 1
            return
        clique = re.search(r"""(?:window\.open|location\.href\s*=)\s*\(?\s*['"]([^'"]+)['"]""",
                           dict(attrs).get("onclick") or "")
        if clique and tag != "a" and self._link is None:
            self._link, self._botao = [clique[1], []], tag
            return
        if tag == "a":
            href = (dict(attrs).get("href") or "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                self._link = [href, []]
                self._as.append("link")
            else:                                  # âncora sem destino = título de sanfona
                self._pilha.append(["a", []])
                self._as.append("titulo")
        elif tag in self.TITULOS:
            self._pilha.append([tag, []])

    def _fechar_titulo(self, tag):
        while self._pilha:
            t, partes = self._pilha.pop()
            if t == tag:
                txt = self._limpo(partes)
                if 2 < len(txt) < 300:
                    self.titulo = txt
                    if RE_ANO.search(txt):
                        self.secao = txt
                return

    def handle_endtag(self, tag):
        if tag in self.IGNORAR:
            self._ignorar = max(0, self._ignorar - 1)
            return
        if self._botao and tag == self._botao and self._link:
            href, partes = self._link
            self._link = self._botao = None
            self.links.append(Link(urljoin(self.base, href), self._limpo(partes),
                                   self.rotulo, self.titulo, self.secao))
            return
        if tag == "a" and self._as:
            if self._as.pop() == "link" and self._link:
                href, partes = self._link
                self._link = None
                self.links.append(Link(urljoin(self.base, href), self._limpo(partes),
                                       self.rotulo, self.titulo, self.secao))
            else:
                self._fechar_titulo("a")
        elif tag in self.TITULOS:
            self._fechar_titulo(tag)

    def handle_data(self, data):
        if self._ignorar:
            return
        if self._link is not None:
            self._link[1].append(data)
        for _, partes in self._pilha:
            partes.append(data)
        if self._link is None:
            t = re.sub(r"\s+", " ", data).strip()
            if 3 < len(t) < 250 and not SEM_INFO.match(norm(t)):
                self.rotulo = t
            if RE_EXERCICIO.search(norm(t)):
                self.secao = t


def links_da_pagina(texto_html: str, base: str) -> list[Link]:
    p = ExtratorLinks(base)
    p.feed(texto_html)
    p.close()
    return p.links


# ── Estratégias: cada uma devolve a lista de documentos publicados ──────────

def anos_de_pagina(anos: list[int]) -> list[int]:
    """Páginas por ano: os anos pedidos e o seguinte (o anual sai no ano seguinte)."""
    extra = max(anos) + 1
    return sorted(set(anos) | ({extra} if extra <= date.today().year else set()))


RE_DATA_PUB = re.compile(r"^\W*(?:data (?:de )?publicacao:?\s*|ultima modificacao\s*)?(\d{2})/(\d{2})/(20\d\d)"
                         r"(?:\s+\d\dh\d\d)?$")


def _por_ano(url: str, anos: list[int]) -> list[tuple[str, int | None]]:
    return [(url.format(ano=a), a) for a in anos_de_pagina(anos)] if "{ano}" in url else [(url, None)]


def _html_ou_none(s: requests.Session, url: str, ano_pag: int | None) -> tuple[str, str] | None:
    try:
        return ler_html(s, url)
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 404 and ano_pag:
            return None                            # página do ano ainda não existe
        raise


def via_pagina(emp: str, cfg: dict, anos: list[int]) -> list[Doc]:
    s = nova_sessao(cfg)
    alvos = []                                     # (url, ano da página, texto do link que levou a ela)
    for p in cfg.get("paginas", []):
        alvos += [(u, a, "") for u, a in _por_ano(p, anos)]
    # índices: páginas cujos links (regex 'seguir' na URL, 'seguir_texto' no texto)
    # levam às páginas com os arquivos; o texto do link vira contexto do período
    for ind in cfg.get("indices", []):
        for u, a in _por_ano(ind, anos):
            if (pag := _html_ou_none(s, u, a)) is None:
                continue
            for l in links_da_pagina(*pag):
                if re.search(cfg["seguir"], l.url) and \
                        (not cfg.get("seguir_texto") or re.search(cfg["seguir_texto"], norm(l.texto))):
                    alvos.append((l.url, a, l.texto))
    docs, vistos = [], {}
    for url, ano_pag, contexto in dict.fromkeys(alvos):
        if (pag := _html_ou_none(s, url, ano_pag)) is None:
            continue
        for l in links_da_pagina(*pag):
            nome = nome_arquivo(l.url)
            tipo = tipo_link(l.url, nome)
            if tipo is None:
                continue
            # "28/05/2026" / "Data publicação: 15/09/2026" ao lado do link = data de
            # publicação, não período
            data, rotulo, titulo = "", l.rotulo, l.titulo
            if m := RE_DATA_PUB.match(norm(rotulo)):
                data, rotulo = f"{m[3]}-{m[2]}-{m[1]}", ""
            if m := RE_DATA_PUB.match(norm(titulo)):
                data, titulo = data or f"{m[3]}-{m[2]}-{m[1]}", ""
            # texto do link que é só o nome do arquivo (DSpace da Embrapa) não descreve;
            # aí vale o texto do índice que levou à página (título do item)
            texto = "" if re.fullmatch(r"[\w.\-()]+\.(pdf|zip)", l.texto.strip(), re.I) else l.texto
            desc = next((t for t in (texto, contexto, l.texto, rotulo, titulo) if informativo(t)), nome)
            if cfg.get("so_link"):
                # o contexto em volta engana (EPE: tabela com os anos no cabeçalho —
                # o último, "2025", vira rótulo/título de todos os links)
                fontes = [l.texto, nome, str(ano_pag or ""), contexto]
            else:
                fontes = [l.texto, nome, str(ano_pag or ""), rotulo, titulo, l.secao, contexto]
            # regex_periodo: um padrão ou lista (vale o 1º que casar); sem grupo 'tri' = anual
            rxs = cfg.get("regex_periodo") or []
            for rx in [rxs] if isinstance(rxs, str) else rxs:
                if m := re.search(rx, norm(nome)):
                    fontes.insert(0, f"{m.groupdict().get('tri') or 4}o trimestre de {m['ano']}")
                    break
            ano, tri = identificar(fontes)
            d = Doc(emp, url_download(l.url), desc, nome, fontes, data=data, ano=ano, tri=tri, tipo=tipo,
                    sessao=s)
            nota = (tri is not None and ano is not None, informativo(l.texto))
            if l.url in vistos:                    # mesmo arquivo linkado de novo (ícone, etc.)
                i, nota_ant = vistos[l.url]
                if nota > nota_ant:
                    d.ordem = docs[i].ordem
                    docs[i] = d
                    vistos[l.url] = (i, nota)
                continue
            d.ordem = len(docs)
            vistos[l.url] = (len(docs), nota)
            docs.append(d)
    return docs


def via_wordpress(emp: str, cfg: dict, anos: list[int]) -> list[Doc]:
    s = nova_sessao(cfg)
    api = cfg["site"].rstrip("/") + "/wp-json/wp/v2/media"
    docs = {}
    for termo in cfg["busca"]:
        pg = 1
        while True:
            r = obter(s, api, params={"search": termo, "per_page": 100, "page": pg, "orderby": "date",
                                      "after": f"{min(anos)}-01-01T00:00:00",
                                      "_fields": "id,date,title,source_url,mime_type"})
            if r.status_code == 400:               # passou da última página
                break
            r.raise_for_status()
            for m in r.json():
                if m["id"] in docs:
                    continue
                titulo = html.unescape(m["title"]["rendered"])
                nome = unquote(m["source_url"].rsplit("/", 1)[-1])
                ano, tri = identificar([titulo, nome])
                if ano is None and tri is not None and m.get("date"):
                    # sem ano no título nem no arquivo ("RAI 2º Trimestre"): sai da data de envio
                    y, mes = int(m["date"][:4]), int(m["date"][5:7])
                    ano = y if tri < 4 and mes > 3 * tri else y - 1
                docs[m["id"]] = Doc(emp, m["source_url"], titulo, nome, [titulo, nome], m["date"], ano, tri,
                                    tipo="pdf" if m.get("mime_type") == "application/pdf" else "outro", sessao=s)
            if pg >= int(r.headers.get("X-WP-TotalPages", 1)):
                break
            pg += 1
    return list(docs.values())


def _sharepoint_convidado(s: requests.Session, link: str) -> tuple[str, str]:
    """Abre um link público do SharePoint; devolve (url do site, caminho do item)."""
    r = obter(s, link)
    if "login.microsoftonline" in r.url:
        raise RuntimeError("link do SharePoint pede login (deixou de ser público?)")
    u = urlparse(r.url)
    q = parse_qs(u.query)
    caminho = q.get("id", [""])[0]
    if not caminho and q.get("sourcedoc"):         # abriu no visualizador do Office
        site = f"{u.scheme}://{u.netloc}" + u.path.split("/_layouts")[0]
        return site, "UniqueId=" + q["sourcedoc"][0].strip("{}")
    if not caminho:
        raise RuntimeError("SharePoint não devolveu o caminho do item")
    return f"{u.scheme}://{u.netloc}" + "/".join(caminho.split("/")[:3]), caminho


def _sharepoint_download(site: str, caminho: str) -> str:
    if caminho.startswith("UniqueId="):
        return f"{site}/_layouts/15/download.aspx?{caminho}"
    return f"{site}/_layouts/15/download.aspx?SourceUrl={quote(caminho)}"


def via_sharepoint(emp: str, cfg: dict, anos: list[int]) -> list[Doc]:
    s = nova_sessao(cfg)
    site, raiz = _sharepoint_convidado(s, cfg["link"])
    H = {"Accept": "application/json;odata=nometadata"}

    def itens(pasta, tipo):
        p = pasta.replace("'", "''")
        r = obter(s, f"{site}/_api/web/GetFolderByServerRelativeUrl('{quote(p)}')/{tipo}"
                     f"?$select=Name,ServerRelativeUrl,TimeLastModified", headers=H)
        r.raise_for_status()
        return r.json().get("value", [])

    docs = []

    def varrer(pasta, nivel):
        nome_pasta = pasta.rsplit("/", 1)[-1]
        for f in itens(pasta, "Files"):
            nome = f["Name"]
            ano, tri = identificar([nome, nome_pasta])
            docs.append(Doc(emp, _sharepoint_download(site, f["ServerRelativeUrl"]), nome, nome,
                            [nome, nome_pasta], f.get("TimeLastModified", ""), ano, tri, len(docs),
                            "outro" if EXT_OUTRO.search(nome.lower()) else "pdf", s))
        if nivel < 2:
            for sub in itens(pasta, "Folders"):
                if nivel == 0 and re.fullmatch(r"20\d\d", sub["Name"]) and int(sub["Name"]) < min(anos):
                    continue                       # anos fora do pedido
                varrer(sub["ServerRelativeUrl"], nivel + 1)

    varrer(raiz, 0)
    return docs


def via_mziq(emp: str, cfg: dict, anos: list[int]) -> list[Doc]:
    s = nova_sessao(cfg)
    url = f"https://api.mziq.com/mzfilemanager/company/{cfg['id']}/filter/categories/year/meta"
    docs = []
    for ano in anos:
        r = obter(s, url, "POST", json={"year": str(ano), "categories": cfg["categorias"],
                                        "language": "pt_BR", "published": True})
        r.raise_for_status()
        for m in r.json()["data"]["document_metas"]:
            titulo = m.get("file_title") or ""
            docs.append(Doc(emp, m["file_url"], titulo, m.get("file_name_original") or titulo, [titulo],
                            m.get("file_published_date") or m.get("file_date") or "",
                            m.get("file_year"), m.get("file_quarter"), len(docs), "pdf", s))
    return docs


def via_manual(emp: str, cfg: dict, anos: list[int], raiz: Path) -> list[Doc]:
    arq = raiz / LINKS_MANUAIS
    if not arq.exists():
        return []
    t = pd.read_csv(arq, sep=";", dtype=str).fillna("")
    t = t[t["empresa"].str.strip().str.upper() == emp.upper()]
    s = nova_sessao(cfg)
    return [Doc(emp, r.url.strip(), getattr(r, "obs", "") or "link manual", nome_arquivo(r.url), [],
                "", int(r.ano), int(r.tri), i, "pdf", s, manual=True) for i, r in enumerate(t.itertuples())]


def via_govbr(emp: str, cfg: dict, anos: list[int]) -> list[Doc]:
    """gov.br novo (Plone/Volto): a API ++api++/@search lista todos os arquivos de
    'url_pasta' e subpastas; o caminho traz ano e trimestre (".../2025-1/1o-trimestre/x.pdf")."""
    s = nova_sessao(cfg)
    base = cfg["url_pasta"].rstrip("/")
    m = re.match(r"(https://www\.gov\.br/[^/]+)(/.+)$", base)
    api = f"{m[1]}/++api++{m[2]}/@search"
    docs, inicio = [], 0
    while True:
        r = obter(s, api, params={"portal_type": "File", "b_size": 500, "b_start": inicio, "sort_on": "path",
                                  "metadata_fields": ["created", "mime_type"]},
                  headers={"Accept": "application/json"})
        r.raise_for_status()
        j = r.json()
        for it in j.get("items", []):
            rel = unquote(it["@id"].split(m[2], 1)[-1]).strip("/")
            partes = rel.split("/")
            nome, titulo = partes[-1], it.get("title") or partes[-1]
            pdf = nome.lower().endswith(".pdf") or it.get("mime_type") == "application/pdf"
            fontes = [titulo, nome] + partes[-2::-1]           # da pasta mais próxima à mais distante
            ano, tri = identificar(fontes)
            docs.append(Doc(emp, it["@id"] + "/@@download/file", titulo, nome, fontes,
                            (it.get("created") or "")[:10], ano, tri, len(docs), "pdf" if pdf else "outro", s))
        inicio += len(j.get("items", []))
        if not j.get("items") or inicio >= j.get("items_total", 0):
            return docs


ESTRATEGIAS = {"pagina": via_pagina, "wordpress": via_wordpress,
               "sharepoint": via_sharepoint, "mziq": via_mziq, "govbr": via_govbr}


# ── Escolha do PDF de cada trimestre ────────────────────────────────────────

def fim_periodo(ano: int, tri: int) -> date:
    return date(ano, 3 * tri, 30 if tri in (2, 3) else 31)


def escolher(docs: list[Doc], cfg: dict, anos: list[int]) -> dict:
    """{(ano, tri): [docs em ordem de preferência]} — com 'juntar', todas as partes."""
    grupos = defaultdict(list)
    for d in docs:
        if d.ano is None or d.tri is None:
            d.motivo = d.motivo or "período não identificado"
        elif d.ano not in anos:
            d.motivo = d.motivo or "fora dos anos pedidos"
        # Nome errado na fonte (ex.: RAI do anual 2025 chamado "Anuais 2026")
        elif fim_periodo(d.ano, d.tri) > date.today():
            d.motivo = d.motivo or "período ainda não encerrado"
        elif re.match(r"\d{4}-\d\d-\d\d", d.data or "") and d.data[:10] < fim_periodo(d.ano, d.tri).isoformat():
            d.motivo = d.motivo or "publicado antes do fim do período"
        elif not d.motivo and not d.manual:
            d.motivo = descartar(d, cfg)
        if not d.motivo:
            grupos[(d.ano, d.tri)].append(d)
    if cfg.get("juntar"):
        return {k: sorted(v, key=lambda d: d.ordem) for k, v in grupos.items()}
    return {k: sorted(v, key=lambda d: (pontos(d, cfg), d.data, -d.ordem), reverse=True)
            for k, v in grupos.items()}


# ── Download, gravação e manifesto ──────────────────────────────────────────

def baixar(d: Doc) -> bytes:
    s = d.sessao or nova_sessao()
    url = d.url
    if re.search(r"sharepoint\.com/:b:", url):     # link de compartilhamento → download como convidado
        s = nova_sessao()                          # sessão limpa: cookies de outro link atrapalham
        url = _sharepoint_download(*_sharepoint_convidado(s, url))
    r = obter(s, url)
    r.raise_for_status()
    b = r.content
    if b[:2] == b"PK":                             # .zip (EPE): o PDF das demonstrações lá dentro
        b = pdf_do_zip(b)
    if not b.lstrip()[:5].startswith(b"%PDF"):
        raise ValueError(f"não é PDF ({r.headers.get('content-type', '?')})")
    return b


def pdf_do_zip(b: bytes) -> bytes:
    """Do .zip, o PDF com cara de demonstração (o parecer do auditor e as notas soltas perdem)."""
    z = zipfile.ZipFile(io.BytesIO(b))
    pdfs = [i for i in z.infolist() if i.filename.lower().endswith(".pdf")]
    if not pdfs:
        raise ValueError("zip sem PDF")

    def nota(i):
        n = re.sub(r"[_\-]+", " ", norm(i.filename.rsplit("/", 1)[-1]))
        return (bool(DEMONSTRA.search(n)), -bool(AUDITOR.search(n) or "auditoria" in n),
                -n.startswith("notas"), i.file_size)
    return z.read(max(pdfs, key=nota))


def texto_pdf(b: bytes, paginas: int | None = None) -> str:
    from pypdf import PdfReader
    r = PdfReader(io.BytesIO(b))
    saida = []
    for p in (r.pages if paginas is None else r.pages[:paginas]):
        try:
            saida.append(p.extract_text() or "")
        except Exception:                          # página problemática não derruba a comparação
            saida.append("")
    return "\n".join(saida)


RE_NUMERO = re.compile(r"\(?\d{1,3}(?:\.\d{3})+(?:,\d+)?\)?")


def mesmos_numeros(a: bytes, b: bytes) -> bool:
    """Mesmos valores (multiconjunto de números 1.234.567) nos dois PDFs: o arquivo
    mudou (capa, assinatura, nova diagramação) mas os números não — não é reapresentação."""
    try:
        na, nb = Counter(RE_NUMERO.findall(texto_pdf(a))), Counter(RE_NUMERO.findall(texto_pdf(b)))
    except Exception:
        return False
    return bool(na) and na == nb


def data_interna(b: bytes) -> str:
    """Data de modificação/criação gravada no PDF ('AAAA-MM-DD hh:mm')."""
    try:
        from pypdf import PdfReader
        meta = PdfReader(io.BytesIO(b)).metadata or {}
        for k in ("/ModDate", "/CreationDate"):
            if m := re.search(r"(\d{4})(\d{2})(\d{2})(\d{2})?(\d{2})?", str(meta.get(k) or "")):
                return f"{m[1]}-{m[2]}-{m[3]} {m[4] or '00'}:{m[5] or '00'}"
    except Exception:
        pass
    return ""


def tem_texto(b: bytes) -> bool:
    """Ao menos 30% das páginas com texto extraível (capas em imagem não contam contra)."""
    try:
        from pypdf import PdfReader
        pags = PdfReader(io.BytesIO(b)).pages
        com = sum(1 for p in pags if len(re.sub(r"\s", "", p.extract_text() or "")) > 50)
        return com >= 0.3 * len(pags)
    except Exception:
        return True


def juntar_pdfs(partes: list[bytes]) -> bytes:
    from pypdf import PdfReader, PdfWriter
    w = PdfWriter()
    for b in partes:
        w.append(PdfReader(io.BytesIO(b)))
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


COLS_MANIFESTO = ["data_coleta", "empresa", "ano", "tri", "caminho", "status", "sha256", "bytes",
                  "url", "descricao", "data_publicacao", "estrategia"]


class Manifesto:
    """Registro do que foi gravado. Guarda o sha256 de cada arquivo (evita
    reler PDFs grandes da rede) e as URLs já baixadas (evita baixar de novo)."""

    def __init__(self, raiz: Path):
        self.arq = raiz / MANIFESTO
        self.df = (pd.read_csv(self.arq, sep=";", dtype=str).fillna("") if self.arq.exists()
                   else pd.DataFrame(columns=COLS_MANIFESTO))
        self.hash = {r.caminho: (r.bytes, r.sha256) for r in self.df.itertuples() if r.sha256}
        self.urls = {(r.empresa, r.ano, r.tri, r.url): r for r in self.df.itertuples() if r.url}
        self.novas = []
        self.lock = threading.Lock()

    def sha_arquivo(self, p: Path, raiz: Path, emp: str, ano: int, tri: int | None) -> str:
        """tri=None: arquivo de nome livre na pasta — só guarda o hash, sem linha no manifesto."""
        rel = str(p.relative_to(raiz))
        tam = str(p.stat().st_size)
        with self.lock:
            if rel in self.hash and self.hash[rel][0] == tam:
                return self.hash[rel][1]
        h = sha256(p.read_bytes())
        if tri is None:
            with self.lock:
                self.hash[rel] = (tam, h)
        else:
            self.registrar(emp, ano, tri, rel, "já existia (sem registro)", h, tam, "", "", "", "")
        return h

    def registrar(self, emp, ano, tri, caminho, status, h, tam, url, desc, data_pub, estrategia):
        with self.lock:
            self.hash[caminho] = (str(tam), h)
            self.novas.append(dict(zip(COLS_MANIFESTO, [
                datetime.now().strftime("%Y-%m-%d %H:%M"), emp, str(ano), str(tri), caminho, status,
                h, str(tam), url, desc, data_pub, estrategia])))

    def salvar(self):
        if self.novas:
            pd.concat([self.df, pd.DataFrame(self.novas)], ignore_index=True).to_csv(
                self.arq, sep=";", index=False, encoding="utf-8-sig")


def caminho_destino(raiz: Path, emp: str, cfg: dict, ano: int, tri: int, ext: str = ".pdf",
                    prefixo: str = "") -> Path:
    pasta = raiz / cfg.get("grupo", "Não Dependentes") / cfg.get("pasta", emp) / str(ano)
    nome = f"anual_{ano}" if tri == 4 else f"{tri}tri_{ano}"
    return pasta / f"{prefixo}{nome}{ext}"


def gravar(conteudo: bytes, chave: str, destino: Path, raiz: Path, man: Manifesto,
           emp: str, ano: int, tri: int, conferir: bool) -> tuple[str, Path]:
    """Grava sem sobrescrever. 'chave' = sha256 do conteúdo (ou das partes)."""
    versoes = [destino] + sorted(destino.parent.glob(f"{destino.stem}_v*{destino.suffix}"),
                                 key=lambda p: int(re.search(r"_v(\d+)$", p.stem)[1]))
    existentes = [p for p in versoes if p.exists()]
    # anual baixado à mão às vezes foi salvo como 4tri_AAAA.pdf
    apelido = destino.with_name(f"4tri_{ano}{destino.suffix}") if tri == 4 else None
    candidatos = existentes + ([apelido] if apelido and apelido.exists() else [])
    for p in candidatos:
        if man.sha_arquivo(p, raiz, emp, ano, tri) == chave:
            return ("igual ao existente" if conferir else "já tinha"), p
    # o mesmo arquivo salvo à mão com outro nome (ex.: demonstrações_financeiras_4tri_2025.pdf)
    padrao = re.compile(r"^(cvm_)?(\dtri|anual)_\d{4}(_v\d+)?\.\w+$")
    if destino.parent.exists():
        for p in sorted(destino.parent.glob(f"*{destino.suffix}")):
            if not padrao.match(p.name) and man.sha_arquivo(p, raiz, emp, ano, None) == chave:
                return ("igual ao existente" if conferir else "já tinha") + f" ({p.name})", p
    # arquivo diferente, mas talvez os mesmos números (nova capa, assinatura, diagramação)
    if candidatos and destino.suffix == ".pdf" and mesmos_numeros(candidatos[-1].read_bytes(), conteudo):
        return f"mesmos números de {candidatos[-1].name}", candidatos[-1]
    if not existentes:
        alvo, status = destino, ("faltava" if conferir else "novo")
        if apelido and apelido.exists():
            status += f" (difere de {apelido.name})"
    else:
        alvo = destino.with_name(f"{destino.stem}_v{len(versoes) + 1}{destino.suffix}")
        status = "DIFERE do existente" if conferir else f"VERSAO NOVA ({alvo.stem.rsplit('_', 1)[1]}) - conferir"
    if not conferir:
        alvo.parent.mkdir(parents=True, exist_ok=True)
        alvo.write_bytes(conteudo)
    return status, alvo


def nao_mudou(opcoes: list[list[Doc]], man: Manifesto, emp: str, ano: int, tri: int) -> bool:
    """Alguma opção (lista de partes) já foi baixada antes e o servidor informa o
    mesmo tamanho → não baixa de novo. Link novo no site = baixa."""
    for partes in opcoes:
        reg = man.urls.get((emp, str(ano), str(tri), " | ".join(x.url for x in partes)))
        if reg is None:
            continue
        if len(partes) > 1:
            return True
        try:
            h = obter(partes[0].sessao or nova_sessao(), partes[0].url, "HEAD", allow_redirects=True,
                      timeout=(20, 40))
            tam = h.headers.get("content-length")
            if not (h.ok and tam and tam != reg.bytes):
                return True
        except requests.RequestException:
            return True
    return False


# ── CVM (companhias abertas) ────────────────────────────────────────────────

_CVM_LOCK = threading.Lock()


def zip_cvm(tipo: str, ano: int, s: requests.Session) -> Path | None:
    """Baixa (com cache local) o zip ITR/DFP do ano; None se ainda não existe."""
    url = f"https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/{tipo}/DADOS/{tipo.lower()}_cia_aberta_{ano}.zip"
    with _CVM_LOCK:
        h = obter(s, url, "HEAD")
        if h.status_code == 404:
            return None
        h.raise_for_status()
        marca = re.sub(r"\W", "", h.headers.get("last-modified", "")) + h.headers.get("content-length", "")
        cache = Path(tempfile.gettempdir()) / "cvm_cache" / f"{tipo.lower()}_{ano}_{marca}.zip"
        if not cache.exists():
            cache.parent.mkdir(exist_ok=True)
            r = obter(s, url)
            r.raise_for_status()
            cache.write_bytes(r.content)
        return cache


def coletar_cvm(empresas: dict, anos: list[int]) -> dict:
    """{empresa: [(ano, tri, versao, data_receb, url, csv_bytes)]} para as empresas 'cvm'."""
    s = nova_sessao()
    cnpjs = {cfg["cnpj"]: emp for emp, cfg in empresas.items()}
    saida = defaultdict(list)
    for ano in anos:
        for tipo in ("ITR", "DFP"):
            z_path = zip_cvm(tipo, ano, s)
            if z_path is None:
                continue
            url = f"https://dados.cvm.gov.br/dados/CIA_ABERTA/DOC/{tipo}/DADOS/{tipo.lower()}_cia_aberta_{ano}.zip"
            with zipfile.ZipFile(z_path) as z:
                cad = pd.read_csv(z.open(f"{tipo.lower()}_cia_aberta_{ano}.csv"), sep=";",
                                  encoding="latin1", dtype=str)
                cad = cad[cad.CNPJ_CIA.isin(cnpjs)].copy()
                if cad.empty:
                    continue
                cad["VERSAO"] = cad.VERSAO.astype(int)
                ult = cad.sort_values("VERSAO").groupby(["CNPJ_CIA", "DT_REFER"]).tail(1)
                partes = []
                for nome in z.namelist():
                    m = re.match(rf"{tipo.lower()}_cia_aberta_(BPA|BPP|DRE|DRA|DFC_MD|DFC_MI|DVA|DMPL)_(con|ind)_{ano}\.csv$", nome)
                    if m:
                        d = pd.read_csv(z.open(nome), sep=";", encoding="latin1", dtype=str)
                        d = d[d.CNPJ_CIA.isin(cnpjs)]
                        d.insert(0, "demonstrativo", m[1])
                        d.insert(1, "visao", "consolidado" if m[2] == "con" else "individual")
                        partes.append(d)
            linhas = pd.concat(partes, ignore_index=True)
            linhas["VERSAO"] = linhas.VERSAO.astype(int)
            for r in ult.itertuples():
                tri = int(r.DT_REFER[5:7]) // 3
                d = linhas[(linhas.CNPJ_CIA == r.CNPJ_CIA) & (linhas.DT_REFER == r.DT_REFER) &
                           (linhas.VERSAO == r.VERSAO)]
                if len(d):
                    csv = d.to_csv(sep=";", index=False).encode("utf-8-sig")
                    saida[cnpjs[r.CNPJ_CIA]].append((int(r.DT_REFER[:4]), tri, r.VERSAO, r.DT_RECEB, url, csv))
    return saida


# ── Execução por empresa ────────────────────────────────────────────────────

def processar(emp: str, cfg: dict, anos: list[int], raiz: Path, man: Manifesto, modo: str,
              verboso: bool, rebaixar: bool) -> tuple[list[dict], list[str]]:
    est = cfg["estrategia"]
    docs = via_manual(emp, cfg, anos, raiz)
    manuais = {(d.ano, d.tri) for d in docs}
    if est in ESTRATEGIAS:
        docs += [d for d in ESTRATEGIAS[est](emp, cfg, anos) if (d.ano, d.tri) not in manuais]
    if cfg.get("anual_sem_trimestre"):            # "Demonstrações Financeiras 2025" = anual
        for d in docs:
            if d.tri is None and d.ano is not None:
                d.tri = 4
    escolhidos = escolher(docs, cfg, anos)
    log = []
    if verboso:
        usados = {id(d) for v in escolhidos.values() for d in (v if cfg.get("juntar") else v[:1])}
        for d in sorted(docs, key=lambda d: (d.ano or 0, d.tri or 0, d.ordem)):
            per = f"{d.tri}T{d.ano}" if d.tri and d.ano else "?"
            marca = "*" if id(d) in usados else " "
            log.append(f"  {emp:9} {marca} {per:7} {d.descricao[:60]!r:64} {d.motivo:27} {d.arquivo[-45:]}")
    res, baixados = [], {}

    def pegar(d: Doc) -> bytes:
        if d.url not in baixados:
            baixados[d.url] = baixar(d)
        return baixados[d.url]

    juntar = cfg.get("juntar")
    for (ano, tri), cands in sorted(escolhidos.items()):
        destino = caminho_destino(raiz, emp, cfg, ano, tri)
        p0 = pontos(cands[0], cfg)
        empatados = [c for c in cands[:4] if pontos(c, cfg) == p0 and not c.data]
        linha = {"empresa": emp, "periodo": f"{tri}T{ano}" if tri < 4 else f"anual {ano}",
                 "descricao": cands[0].descricao[:70], "data_pub": cands[0].data[:10],
                 "url": cands[0].url if not juntar else f"{len(cands)} partes"}
        if modo == "simular":
            existe = destino.exists() or tri == 4 and destino.with_name(f"4tri_{ano}.pdf").exists()
            res.append({**linha, "status": "existe" if existe else "a baixar"})
            continue
        opcoes = [cands] if juntar else [[c] for c in ([cands[0]] + empatados)]
        if modo == "gravar" and not rebaixar and nao_mudou(opcoes, man, emp, ano, tri):
            res.append({**linha, "status": "sem mudança"})
            continue
        if not juntar and len(empatados) > 1:
            # empate sem data na fonte (ex.: CDRJ "Balanço.pdf" e "Balanço-assinado.pdf"):
            # vence o PDF com a data interna mais recente
            for c in empatados:
                try:
                    c.data = data_interna(pegar(c))
                except Exception:
                    pass
            cands = sorted(cands, key=lambda d: (pontos(d, cfg), d.data, -d.ordem), reverse=True)
        erro = None
        for tentativa in ([cands] if juntar else [[c] for c in cands[:3]]):
            try:
                blobs = [pegar(d) for d in tentativa]
            except Exception as e:                  # tenta o próximo candidato
                erro = f"{type(e).__name__}: {str(e)[:80]}"
                continue
            conteudo = juntar_pdfs(blobs) if len(blobs) > 1 else blobs[0]
            chave = sha256(b"".join(sha256(b).encode() for b in blobs)) if len(blobs) > 1 else sha256(conteudo)
            status, alvo = gravar(conteudo, chave, destino, raiz, man, emp, ano, tri, modo == "conferir")
            if not tem_texto(conteudo):
                status += " [sem texto: precisa OCR]"
            if modo == "gravar":
                # 'mesmos números' não grava arquivo: registra só a URL (próxima coleta não rebaixa)
                caminho = "" if status.startswith("mesmos") else str(alvo.relative_to(raiz))
                man.registrar(emp, ano, tri, caminho, status, chave, len(conteudo),
                              " | ".join(d.url for d in tentativa), tentativa[0].descricao,
                              tentativa[0].data, est)
            linha.update(url=tentativa[0].url if len(tentativa) == 1 else linha["url"],
                         descricao=tentativa[0].descricao[:70], data_pub=tentativa[0].data[:10])
            res.append({**linha, "status": status, "arquivo": alvo.name})
            erro = None
            break
        if erro:
            res.append({**linha, "status": f"ERRO {erro}"})
    return res, log


def processar_cvm(empresas: dict, anos: list[int], raiz: Path, man: Manifesto, modo: str) -> list[dict]:
    if modo == "simular":
        return [{"empresa": e, "periodo": "-", "status": "CVM (ITR/DFP)", "descricao": "dados estruturados"}
                for e in empresas]
    res = []
    for emp, itens in coletar_cvm(empresas, anos).items():
        cfg = empresas[emp]
        for ano, tri, versao, receb, url, csv in sorted(itens, key=lambda x: (x[0], x[1])):
            destino = caminho_destino(raiz, emp, cfg, ano, tri, ".csv", "cvm_")
            status, alvo = gravar(csv, sha256(csv), destino, raiz, man, emp, ano, tri, modo == "conferir")
            if modo == "gravar" and status != "já tinha":
                man.registrar(emp, ano, tri, str(alvo.relative_to(raiz)), status, sha256(csv), len(csv),
                              url, f"CVM versão {versao}", receb, "cvm")
            res.append({"empresa": emp, "periodo": f"{tri}T{ano}" if tri < 4 else f"anual {ano}",
                        "status": status, "arquivo": alvo.name, "descricao": f"CVM versão {versao}",
                        "data_pub": receb})
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("empresas", nargs="*", help="padrão: todas do catálogo")
    hoje = date.today().year
    ap.add_argument("--anos", nargs="+", type=int, default=[hoje - 1, hoje])
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--simular", action="store_true", help="só lista o que baixaria")
    g.add_argument("--conferir", action="store_true", help="baixa e compara, sem gravar")
    ap.add_argument("-v", "--verboso", action="store_true", help="mostra todos os links encontrados")
    ap.add_argument("--rebaixar", action="store_true", help="baixa mesmo o que não mudou")
    ap.add_argument("--destino", type=Path, default=RAIZ, help="pasta raiz dos PDFs")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")

    modo = "simular" if a.simular else "conferir" if a.conferir else "gravar"
    nomes = {k.upper(): k for k in FONTES}
    alvo = [nomes.get(e.upper()) or sys.exit(f"empresa fora do catálogo: {e}") for e in a.empresas] or list(FONTES)
    man = Manifesto(a.destino)
    resultados = []
    cvm = {e: FONTES[e] for e in alvo if FONTES[e]["estrategia"] == "cvm"}
    outras = [e for e in alvo if e not in cvm]

    with ThreadPoolExecutor(6) as ex:
        futuros = {ex.submit(processar, e, FONTES[e], a.anos, a.destino, man, modo, a.verboso, a.rebaixar): e
                   for e in outras}
        if cvm:
            futuros[ex.submit(processar_cvm, cvm, a.anos, a.destino, man, modo)] = "CVM"
        for f in as_completed(futuros):
            emp = futuros[f]
            try:
                r = f.result()
                res, log = r if isinstance(r, tuple) else (r, [])
            except Exception as e:
                res, log = [{"empresa": emp, "periodo": "-", "status": f"ERRO {type(e).__name__}: {str(e)[:90]}"}], []
            if not res and emp != "CVM":
                res = [{"empresa": emp, "periodo": "-", "status": "nenhum documento encontrado"}]
            resultados += res
            print(f"{emp:11} {len(res):3} período(s)", flush=True)
            for l in log:
                print(l)

    if modo == "gravar":
        man.salvar()
    df = pd.DataFrame(resultados)
    for c in ("arquivo", "descricao", "data_pub"):
        if c not in df:
            df[c] = ""
    df = df.fillna("").sort_values(["empresa", "periodo"])
    with pd.option_context("display.width", 250, "display.max_rows", 1000, "display.max_colwidth", 70):
        print("\n" + df[["empresa", "periodo", "status", "arquivo", "data_pub", "descricao"]].to_string(index=False))
        print("\n" + df["status"].str.replace(r"\(.*", "", regex=True).str.strip().value_counts().to_string())


if __name__ == "__main__":
    main()
