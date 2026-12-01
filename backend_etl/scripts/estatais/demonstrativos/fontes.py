"""
Catálogo de fontes — onde e como cada estatal publica suas demonstrações
=========================================================================
Uma entrada por empresa. A chave é o nome usado no projeto; 'pasta' é o nome
da pasta em contas_contábeis_pdf (quando difere). Mudou o site da empresa?
Corrija aqui — o coletor (coletar.py) não tem regra de empresa no código.

Estratégias:
  pagina      Página(s) HTML com links para os PDFs (também botões com
              onclick="window.open(...)" e .zip com o PDF dentro). '{ano}' na
              URL é trocado por cada ano coletado (sites com uma página por
              ano). 'indices' (aceita '{ano}') + 'seguir' (regex na URL) +
              'seguir_texto' (regex no texto, opcional): páginas-índice cujos
              links levam às páginas com os PDFs; o texto desse link entra
              como pista do período.
  govbr       gov.br novo (Volto): a API ++api++/@search lista todos os
              arquivos de 'url_pasta' e subpastas; o caminho dá ano e trimestre.
  wordpress   API pública de mídia do WordPress (/wp-json/wp/v2/media):
              lista todos os arquivos enviados, com título e data.
  sharepoint  Pasta compartilhada do SharePoint/OneDrive (link público):
              lista as subpastas por ano e baixa como convidado.
  mziq        Plataforma de RI MZiq (api.mziq.com): devolve ano e trimestre
              de cada arquivo; 'categorias' = nomes internos da Central de
              Resultados da empresa.
  cvm         Companhia aberta: dados estruturados ITR/DFP da CVM (sem PDF).
  manual      Sem fonte automática: o PDF entra pelo arquivo links_manuais.csv
              (empresa;ano;tri;url) na pasta dos PDFs.

Filtros (opcionais, regex sem acento e minúsculo):
  incluir     o link precisa casar (descrição + nome do arquivo)
  excluir     descarta, além da lista padrão (ouvidoria, editável, parecer...)
  preferir    entre vários PDFs do mesmo trimestre, o que casar vence
  juntar      True: a empresa publica um PDF por demonstrativo; o coletor
              baixa todos do trimestre e junta num só arquivo
  anual_sem_trimestre  True: documento com ano e sem trimestre = anual
  tls_antigo  True: servidor só aceita TLS antigo (Dataprev)
  regex_periodo  regex (ou lista; vale a 1ª que casar) com grupos 'ano' e 'tri'
              aplicada ao nome do arquivo (GHC: DemonstracoesContabeis2025-3.pdf);
              sem o grupo 'tri' = anual
  so_link     True: período só do texto do link e do nome do arquivo (o
              contexto da página engana — EPE)
  grupo       "Dependentes" para as dependentes do Tesouro (padrão: "Não Dependentes")
Nos filtros, '_' e '-' do nome do arquivo viram espaço.

Levantamento das fontes: 12/11/2026 (ver CONTEXT.md).
"""

FONTES = {
    # ── WordPress (API de mídia) ────────────────────────────────────────────
    "HEMOBRAS": {
        "estrategia": "wordpress", "site": "https://www.hemobras.gov.br",
        "busca": ["Demonstrações Financeiras"],
    },
    "PPSA": {
        # O PDF trimestral é o "book" do auditor (RAI + demonstrações); títulos
        # variam ("PPSA RAI 1º trim. 2025 BOOK", "RAI 2º Trimestre",
        # anual "Book RAI_DFs_PPSA 2025")
        "estrategia": "wordpress", "site": "https://www.presalpetroleo.gov.br",
        "busca": ["trim", "book"], "anual_sem_trimestre": True,
        "excluir": r"fonte e uso|e ?book|portfolio|tenders",
    },
    "NAV": {
        # 'trimestre' traz o relatório "Valor Público"; RAI_ é o parecer;
        # ALADA é a subsidiária. O anual se chama "Demonstrações Financeiras
        # Anuais NAV Brasil AAAA"
        "estrategia": "wordpress", "site": "https://www.navbrasil.gov.br",
        "busca": ["Demonstrações Contábeis", "Demonstrações Financeiras"],
        "excluir": r"alada",
    },
    "APS": {
        # Site fora do ar em 12/11/2026 ("Database Error"); é WordPress —
        # conferir a busca quando voltar. Página: /informacoes-financeiras/
        "estrategia": "wordpress", "site": "https://www.portodesantos.com.br",
        "busca": ["Demonstrações Financeiras", "trimestre"],
    },

    # ── Páginas HTML ────────────────────────────────────────────────────────
    "INFRAERO": {
        # É WordPress, mas a página mostra só a versão vigente — a API traz
        # também as substituídas (1T2026 enviado em 02/06, 17/06 e 21/09)
        "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://transparencia.infraero.gov.br/relatorios-anuais/"],
        "incluir": r"demonstra|(?<![a-z])itr(?![a-z])",
    },
    "ABGF": {
        # O PDF publicado é o relatório do auditor COM as demonstrações
        "pasta": "AGBF", "estrategia": "pagina",
        "paginas": ["https://www.abgf.gov.br/transparencia-e-governanca/prestacao-de-contas/demonstracoes-financeiras/"],
    },
    "EMGEA": {
        # 1ª página = trimestrais; 2ª = anuais ("... - Exercício AAAA")
        "estrategia": "pagina",
        "paginas": ["https://www.emgea.gov.br/Home/Page/cc73d3d0-d3ca-426f-a48a-0d715011a9c6",
                    "https://www.emgea.gov.br/Componente/MateriaById/2b2f6705-5680-417f-a30f-a7e5f69e7f54"],
    },
    "CDC": {
        # Wix: o link diz só ".PDF"; período vem do rótulo ao lado e do
        # "Exercício de AAAA" acima
        "estrategia": "pagina",
        "paginas": ["https://www.docasdoceara.com.br/transparencia-prestacao-de-contas"],
    },
    "CODERN": {
        # A página tem também os resumos contábeis mensais ("2025.03 – Março").
        # Por trimestre: "Demonstrações Contábeis" (PDF irregular — no 3T25 só
        # BP e DRE, no 1T25 é o resumo contábil escaneado), planilha e notas
        # (xlsx/docx) e o relatório do auditor, que traz o conjunto completo
        # (BP, DRE, DFC, DMPL e notas) como nas outras empresas: preferido.
        # 4T2025 só saiu em xlsx/docx (sem PDF).
        "estrategia": "pagina",
        "paginas": ["https://codern.com.br/p/demonstrativos-financeiros-{ano}"],
        "incluir": r"demonstra|auditoria",
        "excluir": r"notas explicativas",
        "preferir": r"auditoria independente",
    },
    "ECT": {
        # O anual é só "Demonstrações Contábeis de AAAA"
        "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://www.correios.com.br/acesso-a-informacao/institucional/publicacoes/demonstracoes-financeiras"],
    },
    "SERPRO": {
        # Link "Demonstrações Contábeis e Notas Explicativas"; o arquivo do
        # 1T2026 se chama ..._notasexplicativas_.pdf. O anual fica em
        # "Contas Anuais" (arquivo ..._04trim_notasexplicativas_final.pdf)
        "estrategia": "pagina",
        "paginas": ["https://www.transparencia.serpro.gov.br/acesso-a-informacao/demonstracoes-financeiras/{ano}",
                    "https://www.transparencia.serpro.gov.br/acesso-a-informacao/contas-anuais/{ano}"],
    },
    "CDRJ": {
        # Arquivos com nome genérico ("Balanço.pdf"): trimestre vem do título
        # da seção ("1º Trimestre"), ano da página
        "estrategia": "pagina",
        "paginas": ["https://www.portosrio.gov.br/pt-br/acesso-a-informacao/auditorias/demonstracoes-financeiras/detalhamento-{ano}"],
        "incluir": r"balan|demonstra",
    },
    "CODEVASF": {
        "grupo": "Dependentes", "estrategia": "pagina",
        "paginas": ["https://www.gov.br/codevasf/pt-br/acesso-a-informacao/auditorias/demonstracoes-financeiras/{ano}"],
    },
    "ENBPar": {
        # Links de compartilhamento do SharePoint (baixados como convidado)
        "estrategia": "pagina",
        "paginas": ["https://enbpar.gov.br/acesso-a-informacao/informacoes-financeiras/informacoes-financeiras-{ano}/"],
        "incluir": r"demonstra",
    },
    "DATAPREV": {
        "estrategia": "pagina", "tls_antigo": True,
        "paginas": ["https://www.dataprev.gov.br/acesso-informacao/receitas-e-despesas/demonstracoes-financeiras/contas-anuais-{ano}"],
        "incluir": r"demonstra",
    },
    "CMB": {
        # Link diz só "PDF"; período no título da seção
        "estrategia": "pagina",
        "paginas": ["https://www.casadamoeda.gov.br/portal/a-empresa/demonstracoes-financeiras/demonstracoes-financeiras.html"],
    },
    "CODEBA": {
        # Arquivos numerados (26882.PDF); período no texto do link; anual sem
        # trimestre ("Demonstrações Financeiras e Notas explicativas - 2025")
        "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://www.codeba.gov.br/eficiente/sites/portalcodeba/pt-br/site.php?secao=demonstracoes_financeiras"],
    },
    "CEASAMINAS": {
        # 2ª página = anuais ("Demonstrações Financeiras 2025")
        "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://www.transparencia.ceasaminas.com.br/conteudos/ct-demonstracoes-financeiras-trimestrais",
                    "https://www.transparencia.ceasaminas.com.br/conteudos/balanco-patrimonial"],
    },
    "FINEP": {
        # Um artigo por ano; o índice mostra um por página (?start=0 = mais
        # recente). O artigo de 2026 traz também o anual de dez/2025.
        "estrategia": "pagina",
        "indices": ["https://legacy.finep.gov.br/acesso-informacao/116-transparencia/balanco-finep?start=0",
                    "https://legacy.finep.gov.br/acesso-informacao/116-transparencia/balanco-finep?start=1"],
        "seguir": r"balanco-finep/\d+-balanco-finep-20\d\d",
        "incluir": r"dcs e nes|demonstra",
    },
    "EMGEPRON": {
        # Um PDF por demonstrativo; trimestre no título da seção. O domínio
        # marinha.mil.br/emgepron tem Cloudflare; o emgepron.gov.br não.
        "estrategia": "pagina", "juntar": True,
        "paginas": ["https://www.emgepron.gov.br/acessoainformacao/receitas-despesas/infofintri{ano}"],
        "incluir": r"balanco|demonstra",
        "excluir": r"notas explicativas|auditor",
    },

    # ── SharePoint / OneDrive ───────────────────────────────────────────────
    "CEAGESP": {
        # WordPress do site só tem até 2019; desde então, OneDrive público
        "estrategia": "sharepoint",
        "link": "https://ceagesp1-my.sharepoint.com/:f:/g/personal/servicos_portal_ceagesp_gov_br/Eq0YG6O-jO5EkkamkHI44UABeaCIE2B37EzATx1Ikov_xw",
        "excluir": r"(?<![a-z])dou(?![a-z])",      # cópia do Diário Oficial
    },

    # ── MZiq (RI) ───────────────────────────────────────────────────────────
    "CAIXA": {
        # Série 2022–2025 da pasta = BrGaap individual e consolidado
        # (o IFRS é a categoria 'central-ifrs-demonstracoes-contabeis-consolidadas')
        "estrategia": "mziq", "id": "fb86b0b8-b4e9-407b-a575-ba3668a566a9",
        "categorias": ["central-brgaap-demonstracoes-contabeis"],
    },
    "BNDES": {
        # Série 2022–2025 da pasta = consolidado em IFRS (o BRGAAP é a categoria
        # 'demonstrações-financeiras'). Página:
        # ri.bndes.gov.br/informacoes-financeiras/central-de-resultados/bndes/
        "estrategia": "mziq", "id": "0a296115-dd7d-454b-ba26-369893ae3f0c",
        "categorias": ["demonstracoes-financeiras-ifrs"],
    },

    # ── CVM (dados estruturados) ────────────────────────────────────────────
    "BB": {"estrategia": "cvm", "cnpj": "00.000.000/0001-91"},
    "BNB": {"estrategia": "cvm", "cnpj": "07.237.373/0001-20"},   # site só tem semestrais
    "BASA": {"estrategia": "cvm", "cnpj": "04.902.979/0001-44"},
    "PETROBRAS": {"estrategia": "cvm", "cnpj": "33.000.167/0001-01"},

    # ── Dependentes do Tesouro (lista do SIEST: sest-identificacao-empresas-ativas) ──
    # Levantamento: 13/11/2026. A Codevasf está acima, com as páginas.
    "CBTU": {
        # gov.br novo: pasta por ano ("...-2025-1") com subpastas 1o-trimestre... e anual
        "grupo": "Dependentes", "estrategia": "govbr",
        "url_pasta": "https://www.gov.br/cbtu/pt-br/acesso-a-informacao/auditorias/demonstrativos-financeiros",
    },
    "TRENSURB": {
        # Uma página com todos os anos; o anual é "demonstracoes_contabeis_integral-AAAA"
        "grupo": "Dependentes", "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://www.gov.br/trensurb/pt-br/acesso-a-informacao/transparencia-e-prestacao-de-contas/processo-de-contas-anuais/relatorio-da-administracao-e-demonstracoes-financeiras"],
    },
    "CONAB": {
        # gov.br antigo: uma pasta por ano (abas carregadas por JavaScript; o slug
        # mudou em 2026 de "demonstracoes-contabeis-AAAA" para "AAAA")
        "grupo": "Dependentes", "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://www.gov.br/conab/pt-br/acesso-a-informacao/auditorias/prestacao-de-contas/demonstracoes-financeiras-auditadas/demonstracoes-contabeis-{ano}",
                    "https://www.gov.br/conab/pt-br/acesso-a-informacao/auditorias/prestacao-de-contas/demonstracoes-financeiras-auditadas/{ano}"],
    },
    "EBSERH": {
        # Rede Ebserh agora assina "HU Brasil" (gov.br/hubrasil); página por ano →
        # uma pasta por trimestre. Site instável (503) em 13/11/2026
        "grupo": "Dependentes", "estrategia": "pagina",
        "indices": ["https://www.gov.br/hubrasil/pt-br/acesso-a-informacao/receitas-e-despesas/demonstracoes-financeiras/{ano}"],
        "seguir": r"demonstracoes-contabeis-\do-trimestre-de-20\d\d/?$",
    },
    "EBC": {
        # Uma página com todos os anos; cada PDF tem uma versão "-ocr" (com texto)
        "grupo": "Dependentes", "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://acessoainformacao.ebc.com.br/auditorias/demonstracoes-financeiras/"],
        "preferir": r"(?<![a-z])ocr(?![a-z])",
        # o "-ocr" do parecer não pode vencer as DFs (o caminho do site é /auditorias/)
        "excluir": r"relatorio (dos )?auditor|auditoria independente|parecer",
    },
    "NUCLEP": {
        # Drupal; anual = "Demonstrações Financeiras - Publicação ano AAAA"
        "grupo": "Dependentes", "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://www.nuclep.gov.br/receitas-e-despesas/demonstracoes-financeiras"],
        "excluir": r"notas explicativas|(?<![a-z])nexp(?![a-z])",
    },
    "INFRA": {
        # Infra S.A. (ex-Valec/EPL); WordPress, uma página por ano (2026 sem o ano no slug)
        "pasta": "INFRA SA", "grupo": "Dependentes", "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://www.infrasa.gov.br/demonstracoes-contabeis/demonstracoes-financeiras-{ano}/",
                    "https://www.infrasa.gov.br/demonstracoes-contabeis/demonstracoes-financeiras/"],
        "excluir": r"nota informativa",
    },
    "CONCEICAO": {
        # Hospital Nossa Senhora da Conceição (Grupo Hospitalar Conceição - GHC).
        # Links dizem só "PDF"/"Data publicação:"; período no nome, que muda de padrão:
        # 2025+: DemonstracoesContabeis2025-3.pdf | anual 2024: DemonstracoesContabeis2024-2023.pdf
        # 2023–24: ..._GHC_Demonstracoes_Contabeis_3tr_2023.pdf (4tr = anual) | 2022–24:
        # ..._2022-2°-trimestre_-Demonstracoes-Contabeis_202210.pdf (o leitor genérico acha).
        # Anual 2022 (..._2021_2022.pdf) e 2T2023 (..._2022_2023.pdf) vão em links_manuais.csv.
        "pasta": "CONCEIÇÃO", "grupo": "Dependentes", "estrategia": "pagina",
        "paginas": ["https://www.ghc.com.br/default.asp?idMenu=governanca&idSubMenu=12575"],
        "regex_periodo": [r"demonstracoescontabeis(?P<ano>20\d\d)-(?P<tri>[1-4])(?!\d)",
                          r"demonstracoescontabeis(?P<ano>20\d\d)-20\d\d(?!\d)",
                          r"(?<!\d)(?P<tri>[1-4])tr_(?P<ano>20\d\d)(?!\d)"],
        "incluir": r"demonstrac|trimestre",
        "excluir": r"conciliac",
    },
    "HCPA": {
        # Hospital de Clínicas de Porto Alegre; uma página, sanfona "Demonstrações
        # Contábeis"; link "1º trimestre 2025" / anual "Demonstrações Contábeis 2025"
        "grupo": "Dependentes", "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://www.hcpa.edu.br/acesso-a-informacao/transparencia-e-prestacao-de-contas"],
        "incluir": r"demonstracoes|trimestre|notas explicativas|(?<![a-z])dfs(?![a-z])",
    },
    "IMBEL": {
        # Links sem texto (ícone); período no nome do arquivo; anual = "...-AAAA.pdf"
        "grupo": "Dependentes", "estrategia": "pagina", "anual_sem_trimestre": True,
        "paginas": ["https://www.imbel.gov.br/acesso-informacao/auditorias"],
        "incluir": r"demonstracoes contabeis|demonstracoes financeiras",
    },
    "CEITEC": {
        # SharePoint; os PDFs abrem por botão (onclick window.open). Só http
        # (o https derruba a conexão). Um PDF por demonstrativo (BP, DRE, DRA,
        # DMPL, DFC, DVA) → junta
        "grupo": "Dependentes", "estrategia": "pagina", "anual_sem_trimestre": True, "juntar": True,
        "paginas": ["http://www.ceitec-sa.com/pt/acesso-a-informacao/auditoria"],
        "incluir": r"balan|demonstra|demostra|(?<![a-z])(bp|dre|dra|dfc|dmpl|dva)(?![a-z])|fluxo|mutac|resultado|valor adicionado",
        "excluir": r"notas explicativas|parecer|(?<![a-z])(rre|rrr|raint|paint)(?![a-z])|relatorio|auditoria",
    },
    "CPRM": {
        # Serviço Geológico do Brasil (SGB); Liferay: página do ano → página do
        # trimestre → arquivos ".../documents/d/guest/nome-pdf"
        "grupo": "Dependentes", "estrategia": "pagina",
        "indices": ["https://www.sgb.gov.br/demonstra%C3%A7%C3%B5es-financeiras-{ano}"],
        "seguir": r"trimestre",
    },
    "EMBRAPA": {
        # Publica no repositório Infoteca-e (DSpace). A busca dá 403; a navegação
        # por título funciona → páginas dos itens "Demonstrações financeiras: ..."
        "grupo": "Dependentes", "estrategia": "pagina",
        "indices": ["https://www.infoteca.cnptia.embrapa.br/infoteca/browse?type=title&rpp=100&starts_with=demonstracoes+financeiras"],
        "seguir": r"/handle/doc/\d+$", "seguir_texto": r"^demonstracoes financeiras",
    },
    "EPE": {
        # Tabela com um ano por coluna; desde 2020 um .zip por trimestre
        # ("DF e NE - 1 Trimestre 2025.zip": PDF + planilha + parecer); 2026 em PDF
        "grupo": "Dependentes", "estrategia": "pagina", "so_link": True,
        "paginas": ["https://www.epe.gov.br/pt/transparencia-e-prestacao-de-contas/demonstracoes-contabeis/demonstracoes-financeiras"],
    },
    "TELEBRAS": {"grupo": "Dependentes", "estrategia": "cvm", "cnpj": "00.336.701/0001-04"},
    "AMAZUL": {
        # amazul.mar.mil.br fora do ar em 13/11/2026 (Cloudflare: "DNS resolution
        # error"); marinha.mil.br/amazul dá 403
        "grupo": "Dependentes", "estrategia": "manual",
    },

    # ── Manual ──────────────────────────────────────────────────────────────
    "CDP": {
        # "Portal em Atualização" desde nov/2026; antes era WordPress em
        # cdp.com.br/demonstrativos-contabeis/ — reavaliar quando voltar
        "estrategia": "manual",
    },
}
