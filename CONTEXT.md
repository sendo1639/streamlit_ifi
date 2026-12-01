# Monitor de Economia IFI — Contexto do Projeto

Dashboard Streamlit + pipeline de ETL Python + BigQuery, dando suporte à
produção do RAF (Relatório de Acompanhamento Fiscal) da IFI. Duas grandes
frentes ativas: sustentabilidade das estatais federais, e reestruturação
do monitor de indicadores macroeconômicos.

## Estrutura de pastas

```
monitor_economia_ifi/
├── .github/workflows/           # Pipeline automatizado (GitHub Actions)
├── backend_etl/
│   ├── scripts/
│   │   ├── estatais/             # ETLs de dados das estatais (SIEST, SIGA Brasil)
│   │   ├── fiscal/                # ETLs fiscais (RTN etc.)
│   │   ├── macro/                  # ETLs macroeconômicos (BCB, ANBIMA, Focus, PTAX)
│   │   ├── social/                 # ETLs sociais (Bolsa Família/CadÚnico, Auxílio Brasil)
│   │   └── utils.py                 # Autenticação BigQuery + subir_para_bigquery()
│   └── data/
│       ├── backup/
│       ├── processed/
│       ├── raw/
│       └── historico_auxilio_brasil_congelado.csv
├── frontend_dashboard/
│   └── pages/                       # 01_Macroeconomia.py, 04_Estatais.py, 05_Estatais_2025.py, ...
├── data/
├── notebooks/
├── ambiente/
├── requirements.txt
├── service_account.json              # Credencial BigQuery — confirmar que está no .gitignore
└── exportar_serie_sustentabilidade.py
```

## Infraestrutura crítica — BigQuery Sandbox

- Roda no plano **Sandbox** (sem conta de faturamento vinculada).
- Toda tabela tem expiração **imutável de 60 dias** desde a **criação** — não dá
  pra remover nem estender sem billing.
- **Nenhuma carga reseta esse relógio** (confirmado pelos metadados em
  24/09/2026): nem `append`, nem `if_exists='replace'` do pandas-gbq, nem
  `WRITE_TRUNCATE` — os dois últimos sobrescrevem os dados mas preservam o
  objeto. A regra antiga ("replace reseta") estava **errada**. Só recriar a
  tabela reseta: DROP + CREATE, ou `CREATE OR REPLACE TABLE ... AS SELECT`.
- **Já perdemos dados por causa disso**: `anbima_ettj` expirou em jul/2026;
  e as tabelas de estatais em `dados_fiscais` (`sest_estatais`,
  `estatais_2025`, `siga_brasil_dependentes`) **não existem mais** em
  24/09/2026 — o renovador só varria `dados_macroeconomicos`.
- Mitigação: `backend_etl/scripts/macro/renovar_tabelas_bigquery.py` roda
  como 1º passo do `.yml` e, desde 24/09/2026, varre **todos os datasets**
  do projeto, renovando (copia → apaga → recria) qualquer tabela a ≤5 dias
  de expirar. Em 24/09 salvou `base_consolidada_pbf_cadun` (expiraria 27/09).
  Backups CSV de social e RTN em `data/backup/*_20260924.csv`.
- Limite do Sandbox: 10GB armazenamento, 1TB consulta/mês — longe de ser
  um problema no volume atual (~2,5 milhões de linhas no Focus, por ex.).

## Frente 1 — Estatais (RAF julho 2026)

**Status: maduro no código, mas as TABELAS EXPIRARAM** — `sest_estatais`,
`estatais_2025` e `siga_brasil_dependentes` não existem no BigQuery em
24/09/2026; as páginas 04 e 05 estão sem dado. Os ETLs de estatais não estão
no `.yml`: precisam ser rodados localmente para recriar as tabelas (o
renovador as protege daí em diante).

- `04_Estatais.py` — histórico anual 2008–2024, rubricas de 6 dígitos.
- `05_Estatais_2025.py` — trimestral 2025+, rubricas de 9 dígitos
  (estrutura de contas diferente da anual — não presumir que os códigos
  se correspondem sem checar).
- Aba central: "📉 Sustentabilidade", com Bloco A (não dependentes) e
  Bloco B (dependentes).
- Indicadores: Margem_Op (LARF/RL), Margem_Liq (LLE/RL), RF_RL_pct (RF/RL),
  FCO_LLE (FCO/LLE); para dependentes, "suficiência" = FCO + Subvenção
  para Custeio.
- Achados centrais: INFRAERO e EMGEPRON mascaram déficit operacional com
  receita financeira; ECT (Correios) tem déficit exposto sem colchão;
  CODEVASF, INFRA S.A., EBC e AMAZUL têm subvenção insuficiente em 2025.
- Descoberta metodológica importante: o SIEST classifica Subvenção para
  Custeio como atividade de **financiamento**, não operacional — o FCO
  no banco de dados já vem líquido do subsídio.
- `exportar_serie_sustentabilidade.py` gera a série 2008–2025 completa em
  Excel, formato long, 26 indicadores.
- Bugs de dado já corrigidos: duplicação ENBPar (grupo vs. individual,
  inflava ~27x), case-sensitivity do GRUPO NAV BRASIL, código AFAC
  errado (330019000 → 330031000 corrigido).
- **Bug aberto (10/11/2026) — Passivo Total**: a rubrica antiga 299999 é
  Passivo + PL (= Ativo Total); a nova 120000000 é só o passivo exigível.
  Efeitos: `Endividamento_pct` do `exportar_serie_sustentabilidade.py` dá
  100% para toda empresa em 2008–2024; gráfico "Passivo/Ativo" da
  `04_Estatais.py` (empresas com PL negativo) fica travado em 100%.
  Correção provável no histórico: 299999 − 250000 (validar antes).
  **Validado em 01/12/2026**: 299999 = 210000 + 220000 + 250000 em todas as
  empresas e anos (2008–2024); o passivo exigível é PC + PNC. Corrigido na
  série nova (`indicadores_estatais.py`); o exportador antigo e a página 04
  continuam com o bug.
- Por que as bases são separadas: o SIEST trocou o plano de contas em 2025
  (6 → 9 dígitos), sem ano em comum entre os dois planos. Juntar por
  rubrica não faz sentido; juntar por INDICADOR sim — testado: as 18
  contas-chave emendam 2024→2025 (exceto o Passivo Total acima).

### Leitor de demonstrativos das empresas (desde 10/11/2026)

Objetivo: atualizar as estatais pelos PDFs que as próprias empresas
publicam (a SEST demora meses). Código em
`backend_etl/scripts/estatais/demonstrativos/`:
- `leitor.py` — PDF → todas as linhas de Balanço/DRE/DFC/DVA (nome da conta,
  nota, valor de todas as colunas; coluna de referência = saldo no fim do
  trimestre / acumulado no ano, mesmo critério da transcrição manual).
  Genérico, sem regra por layout; particularidades iriam em
  `config_empresas.json`. Usa `pdfplumber` (posição de cada palavra) — está
  no Python do usuário (`AppData\...\Python313`), **não** no Python da rede.
- `avaliar_gabarito.py` — compara com a transcrição manual 2022–2024
  (`Dados\Desenvolvimento\EmpresasEstatais\(em desenvolvimento) empresas_estatais_trimestral.xlsx`).
- `comparar_siest.py` — compara 5 contas-chave com o SIEST do mesmo trimestre.
- PDFs: `Dados\Desenvolvimento\EmpresasEstatais\contas_contábeis_pdf\<grupo>\<empresa>\<ano>\Ntri_ano.pdf`.

Resultados do teste (ECT, INFRAERO, SERPRO, CDRJ): 3.981 de 3.984 valores
da transcrição manual encontrados (os 3 restantes são erros de sinal na
planilha manual, conferidos no PDF); 2025: 58 de 58 contas-chave
comparáveis iguais ao SIEST (57 exatas, CDRJ 2T25 lucro 733,5 vs 730,3 mi).
Precisam de OCR: ABGF 2022–24, CDP, EMGEPRON (páginas escaneadas), INFRAERO
2T25, PPSA anual 2024/3T25, APS 1T23. PETROBRAS 2024+ é PDF com criptografia
AES (pdfplumber abre; também está na CVM).

2ª rodada (11/11/2026), todas as 27 empresas da transcrição manual:
**23.976 de 26.386 valores (90,9%)**; as 23 não usadas no ajuste inicial
foram de 53% → 89,3% (90,3% sem a CDP, que é escaneada); 4 iniciais 99,9%;
nenhuma regressão. 100%: BB, BNDES, CDC, Ceasaminas, ECT, Finep, Hemobrás,
Serpro; Petrobras 99,5%. Abaixo de 85%: CDP (OCR), APS 35%, Codern 62%,
CMB 80%, PPSA 80%, Dataprev 80%.
Convenções aprendidas da transcrição manual (o leitor segue): visão
CONSOLIDADA quando há Controladora|Consolidado (configurável por empresa
em `config_empresas.json`, chave `"visao"`); acumulado do ano.
Escolha do bloco: só blocos ≤ 4 páginas concorrem (tabelas das notas são
longas); entre blocos parecidos, o consolidado; senão o PRIMEIRO.
Erros achados na planilha manual (conferidos no PDF): sinais trocados em
linhas juntadas (Infraero, CDRJ); ENBPar 3T2024 receita líquida copiada da
coluna de 2023 (PDF: 3.773.061; planilha: 3.579.855).

3ª rodada (11–12/11/2026): **25.446 de 26.386 (96,4%)**; 23 empresas
89,3% → 95,8%; 4 iniciais 99,9%; pares nome+valor 21.493 → 23.410;
nenhuma regressão. APS 35→84%, Codern 62→87%, PPSA 80→99%, Dataprev
80→99,8%, Emgea 90→99%, NAV 90→99,8%, Caixa 94→100%, CMB 80→86%.
O que entrou no leitor (tudo genérico): página com tabela girada 90°
(Codern 1T2022); camada de OCR invisível ("GlyphLessFont") sobreposta ao
texto real — sai; se o texto real for ilegível (fonte sem mapeamento,
"(cid:N)"), fica só ela (CMB 2T2023); pontos-guia que atravessam números
("2....3..4..2" — APS); subtítulo com datas ("findos em 31/03/2022 e
31/03/2021") não é cabeçalho; ano sobre grupo de colunas sem data ("2023"
sobre "2º trimestre | Acumulado" — Emgea, Petrobras); faixas de meses
("Abr-Jun", "Jan-Jun"); "até 30/09/2022 até 30/09/2021" não é faixa (NAV);
demonstrativo de coluna única sem cabeçalho (ENBPar 1T2022, alerta);
rótulos Consolidado/Controladora espaçados ("co nso lidado" — Caixa);
título letra a letra (NAV); Balanço lado a lado com 1 data por lado e
divisão onde começam os nomes do lado direito; dois números na mesma
coluna: fica o mais alinhado (coluna "%" da Dataprev); milhar partido por
OCR ("(45 650)").
`avaliar_gabarito.py` agora aceita planilha em REAIS com PDF em milhares
(Codern 2022, Ceagesp 1T2022): coluna `escala_gabarito`.
Dos 940 valores que faltam: 645 em PDF escaneado/sem texto legível (CDP
2022, APS 1T2023, CMB 3T2023, ABGF 2T2022, BASA 2T2022 com OCR ruim, 2
da NAV 3T2024); 75 Codern 1T2024 (o arquivo `1tri_2024.pdf` é o
**anual de 31/12/2024** — trocado na pasta); 118 erro/convenção na
planilha; 27 BASA 1T2024 (PDF é o formulário ITR resumido da CVM; a
planilha veio das DFs completas); só 75 (0,3%) são casos do leitor.
Mais erros/convenções da planilha manual: ENBPar 3T2024 DRE inteira é a
coluna de 2023; ENBPar 3T2022 "DRE" contém linhas do passivo e 3T2023
"Balanço" contém linhas da DFC; CMB e PPSA 2T2022 DRE usaram o trimestre
isolado (não o acumulado); Codern 1T2022 Balanço com ativo em reais e
passivo em milhares.
Precisam de OCR (acrescentar): CMB 2T e 3T2023 (2T tem camada de OCR da
empresa e já é lida; 3T não), ABGF 2T2022.

### Coleta dos PDFs (desde 12/11/2026)

`backend_etl/scripts/estatais/demonstrativos/fontes.py` (catálogo: onde e
como cada empresa publica) + `coletar.py` (coletor). Fonte dos endereços:
planilha do usuário `EmpresasEstatais\empreas_independentes_dados_cadastrais.xlsx`
(coluna "transparencia /financeiro" tem hyperlinks). Roda LOCAL.
Estratégias (27 de 28 automáticas):

- `wordpress` (API `/wp-json/wp/v2/media`, título + data de envio): Hemobrás,
  PPSA (busca "trim"/"book"), NAV (busca também "Demonstrações Financeiras" —
  o anual é "Demonstrações Financeiras Anuais NAV Brasil AAAA"; exclui ALADA,
  a subsidiária), APS (PENDENTE: em 13/11/2026 o site voltou, mas a mídia do
  WordPress não tem DFs desde 2025 e a "Central de resultados" dá erro 500 —
  as DFs devem estar lá; reavaliar).
- `pagina` (HTML; '{ano}' na URL = uma página por ano; cada link é lido com
  o texto, o rótulo ao lado, o título da seção e o "Exercício de AAAA" acima):
  ABGF, Emgea (2 páginas: trimestrais e anuais), CDC (Wix), Codern
  (`/p/demonstrativos-financeiros-{ano}`; tem resumos mensais; prefere o
  relatório do auditor, que traz BP+DRE+DFC+DMPL+notas — o PDF "Demonstrações
  Contábeis" é irregular, às vezes só BP e DRE; 4T2025 só em xlsx/docx),
  Correios (anual = "Demonstrações Contábeis de AAAA", sem trimestre), Serpro
  (`demonstracoes-financeiras/{ano}` + `contas-anuais/{ano}` para o anual),
  CDRJ (`detalhamento-{ano}`; arquivos "Balanço.pdf", trimestre no título da
  seção), Codevasf (gov.br `/{ano}`), ENBPar (`informacoes-financeiras-{ano}`;
  links do SharePoint baixados como convidado), Dataprev (`contas-anuais-{ano}`,
  precisa TLS antigo), CMB (casadamoeda.gov.br), Codeba (codeba.gov.br),
  Ceasaminas, Finep (legacy.finep.gov.br: índice `?start=N` → artigo por ano;
  o de 2026 traz o anual de dez/2025), Emgepron (emgepron.gov.br
  `infofintri{ano}` — o domínio marinha.mil.br tem Cloudflare; um PDF por
  demonstrativo → o coletor junta), Infraero (página, não a API: a API traz
  as versões substituídas).
- `sharepoint`: Ceagesp (OneDrive público; o WordPress do site parou em 2019).
- `mziq` (api.mziq.com, já dá ano e trimestre): Caixa
  (`central-brgaap-demonstracoes-contabeis` — a série da pasta é BrGaap),
  BNDES (`demonstracoes-financeiras-ifrs` — a série da pasta e da planilha
  manual é o consolidado em IFRS; página ri.bndes.gov.br/.../central-de-resultados/bndes/).
- `cvm` (ITR/DFP, sem PDF; grava `cvm_{tri}tri_{ano}.csv` com todas as
  linhas da última versão): BB, BNB (o site só tem semestrais; a CVM tem
  todos), BASA, Petrobras.
- `manual` (`links_manuais.csv` na pasta dos PDFs: empresa;ano;tri;url;obs):
  CDP ("Portal em Atualização" em 11/2026; era WordPress).

Regras do coletor: período por data de fim de trimestre > "1º trimestre/1T26/
1Q2026/1ª ITR" > mês por extenso ("junho-26"); entre vários PDFs do mesmo
trimestre perde o parecer do auditor, as notas soltas e o "editável"; o mais
recente vence. Nunca sobrescreve: conteúdo diferente vira `_v2` (é como as
reapresentações aparecem — ex.: Infraero publicou o 1T2026 três vezes).
`manifesto_coleta.csv` (na pasta dos PDFs) guarda url, data, sha256; a
coleta seguinte não baixa o que não mudou. Modos: `--simular`, `--conferir`
(baixa e compara com o que existe, sem gravar). Nomes do anual na pasta são
irregulares (anual_AAAA, 4tri_AAAA na Infraero, demonstrações_financeiras_4tri
na Codevasf); o coletor grava `anual_{ano}.pdf` e reconhece `4tri_{ano}.pdf`.
Central de Balanços (Serpro) só tem ANUAIS — reserva para o 4º tri.
Arquivo diferente só vira `_v2` se os NÚMEROS mudarem (multiconjunto de
valores 1.234.567 no texto); nova capa/assinatura = "mesmos números". Empate
sem data na fonte → vence a data interna do PDF mais recente. Avisa PDF sem
texto (<30% das páginas) = precisa OCR. Descarta período ainda não encerrado
ou publicado antes do fim do período (nome errado na fonte — ex.: RAI do
anual 2025 da NAV chamado "Anuais 2026").
Validação (`--conferir`, 2025, 12/11/2026): 37 trimestres idênticos byte a
byte ao baixado à mão, 3 "mesmos números" (Dataprev 1T/2T republicados,
anual Infraero com capas em imagem), 12 diferentes — todos explicados:
reapresentações reais (Serpro 2T/3T2025 republicados com o mesmo nome e
valores revistos; Finep 1T/2T2025 republicados em 2026 com 3 valores
revistos; Infraero 1T2026), arquivo melhor no site (Infraero 2T2025 — o da
pasta quase sem texto), e erros/mistura na pasta: BNDES `2tri_2025.pdf` é
cópia do 1T; BNDES 3T2025 está em BRGAAP e Caixa 1T2025 em IFRS (resto da
série no outro padrão); Codern 2T/3T2025 da pasta são o relatório do
auditor com as DFs, o 1T2025 é o "Resumo Contábil" que o site rotula como
demonstrações (depois, o catálogo passou a preferir o relatório do auditor
da Codern, que é o que a pasta tem no 2T/3T).
Outras regras: notas soltas perdem quando a descrição COMEÇA por "Notas
Explicativas" ("Notas Explicativas - Demonstrações Financeiras da Codevasf");
arquivo idêntico já salvo à mão com outro nome na pasta do ano = "já tinha".

Coleta real (13/11/2026, 2025–2026): 66 PDFs novos + 24 CSVs da CVM;
11 `_v2` (BNDES 2T/3T2025, Caixa 1T2025, Codern 1T2025, Finep 1T/2T2025,
Infraero 1T/2T2025 e 1T2026, Serpro 2T/3T2025) — na leitura, vale a MAIOR
versão; os originais errados da pasta (ex. BNDES `2tri_2025.pdf`) ficaram
para o usuário apagar. Sem texto (OCR): Emgepron (todos), PPSA 3T2025,
1T/2T2026 (só as páginas do auditor têm texto), CMB anual 2025. Hemobrás
publica o anual 2x (Exercício 2025 = `anual_2025.pdf`; "4º Trimestre" =
`4tri_2025.pdf` da pasta; mesmos valores). Faltam: APS (site), CDP (manual),
Codern 4T2025 (só xlsx/docx), Emgepron anual 2025 (não está na página
`infofintri`). A rodada seguinte só baixa o que mudou (manifesto).

Dependentes do Tesouro (13/11/2026): as 17 do SIEST
(`data/processed/sest-identificacao-empresas-ativas.csv`, coluna
`dependencia`) entraram no catálogo com `grupo: "Dependentes"` (pasta
`contas_contábeis_pdf/Dependentes/<sigla>/`), coletadas de 2022 a 2026.
Fontes: CBTU (estratégia nova `govbr` — API `++api++/@search` do gov.br
novo, lista todos os arquivos da pasta com o caminho ano/trimestre), Trensurb,
CONAB (gov.br antigo, links `/view`), EBC (prefere a versão "-ocr"), NUCLEP,
Infra S.A. (pasta `INFRA SA`), GHC (pasta `CONCEIÇÃO`; período no nome
`DemonstracoesContabeis2025-3`), HCPA, IMBEL, CEITEC (botões onclick; um PDF
por demonstrativo → junta), CPRM (site do SGB: ano → trimestre), Embrapa
(repositório Infoteca/DSpace: a busca dá 403, a navegação por título
funciona), EPE (.zip por trimestre com PDF+xlsx+docx+parecer — o coletor
abre o zip), Telebras (CVM), Codevasf. Pendentes: Ebserh (gov.br/hubrasil
dava 503), Amazul (site fora do ar — `manual`), IMBEL com links quebrados no
próprio site (404 em 9 trimestres). Resultado: ~210 arquivos; sem texto
(OCR): CBTU anual 2024, CONAB 2T/3T/anual 2024 e 3T2025, EBC 3T2025 e
anual 2022, EPE 1T2025 (o zip tem xlsx/docx), HCPA 1T/2T2022, NUCLEP anual
2022, CEITEC 1T2022/1T2024. Teste de regressão: as escolhas das não
dependentes (2025–2026) continuaram idênticas às URLs do manifesto.

Rodada incremental (16/11/2026): 3T2026 de BB, BNB, Petrobras, Telebras (CVM),
ECT e Emgea; Codeba anual 2025 (`anual_sem_trimestre`); GHC 2022–2024 (12
períodos — o site tem os anos antigos com outros padrões de nome; `regex_periodo`
agora aceita lista e padrão sem grupo `tri` = anual). Primeiro uso de
`links_manuais.csv` (na raiz da pasta dos PDFs): GHC anual 2022 e 2T2023 (nomes
"2021_2022"/"2022_2023" ambíguos; o 2T2023 é escaneado). Lacunas que a empresa
não publicou (conferido no site e na web): CBTU 1T–3T2023 e 2T2026; CDC, CDRJ,
Ceasaminas, ENBPar 1T/2T2026; CEAGESP, EBC, NUCLEP, Trensurb 2T2026; Emgepron
anual 2025 e 2T2026; Embrapa 2022–2023. Só em formato editável: CEITEC 2026
(CSV por demonstrativo, sem PDF), CPRM 1T2022 (.odt), Codern anual 2025
(xlsx/docx). Ebserh: site dava 502 de novo (depois, em 16/11 15h12, 10
arquivos entraram numa rodada fora da sessão: 2022–1T2026).

### Mapeamento para contas-chave (desde 17/11/2026)

`mapear.py` (linhas do leitor → 43 contas-chave em R$ mil, cada uma com o
código SIEST de 9 dígitos) + `validar_siest.py` (teste automático contra a
planilha do SIEST 2025, `data/processed/Dados_contabeis_2025_extracao_02.06.26.xlsx`,
aba Base: 1T–4T2025, todas as 17 dependentes e as não dependentes). Contas:
Balanço (AT, AC, Disp, Clientes, Estoques, ANC, Imob, Intang, PC, Fornec,
dívida CP/LP, PNC, PT, PL, capital social, lucros acumulados), DRE (RB, RL,
CMV, LB, LARF, resultado financeiro, RF, DF, Subv, LAIR, IR, LLE), DFC (FCO,
D&A, capex, FCI, dividendos+JCP, aportes/AFAC, FCF, caixa final), DVA (VA,
pessoal, impostos, capital de terceiros, capital próprio). Regras por nome
DENTRO da seção (ativo/passivo/PL × circulante/não circulante; DFC
operacional/investimento/financiamento; distribuição da DVA).
Convenções do SIEST (conferidas nos números de 2025):
- FCO_PDF = FCO_SIEST + subvenção (exato em Embrapa, CPRM, NUCLEP, CEITEC,
  Trensurb, Codevasf) — o SIEST põe a subvenção no financiamento; se a DFC
  da empresa já a põe lá (CPRM 2T/3T), não desconta. FCF_SIEST = FCF + subv.
  (É a nota da Tabela 5 do RAF 114: FCO SEST + subvenção = FCO do balanço.)
- Subvenção fora da RL e do LARF; LARF = LAIR − resultado financeiro −
  subvenção (pega o que a empresa põe abaixo do financeiro: ganhos/perdas de
  capital da Codevasf, bens da União da Infraero).
- "Receitas financeiras" do PDF = RF + variações monetárias ativas do SIEST
  (250101000 + 250107010; 71 de 96 batem só assim); idem despesas.
- IR do SIEST = corrente + diferido; dependente sem tributo: LAIR = LLE.
- DVA: VA = pessoal + impostos + cap. terceiros + cap. próprio (342/347);
  cap. próprio = lucro líquido (336/347) — usados para preencher o grupo que falta.
- Passivo exigível = PC + PNC ("total do passivo" das empresas inclui o PL).
- Série dos grupos (BB, BNDES, Caixa, NAV, ENBPar, Petrobras) = consolidado
  do grupo no SIEST ("GRUPO …"); decisão do usuário (17/11): seguir o
  critério do SIEST também para BNDES/Caixa (a pasta do BNDES está em IFRS).
Leitor corrigido junto: unidade "Em reais mil" (HCPA), "(valores em reais)"
do sumário das notas (Emgea), "lucro por ação (em R$)" (ENBPar/CPRM),
"(Em milhares de reais)" no fim de subtítulo longo (ENBPar); a unidade dita
nas páginas dos demonstrativos prevalece; "PL – Nota 10" (o 10 era lido como
valor, CBTU). CBTU 2T/3T2025 diz "(Em Reais)" mas está em milhares — erro da
empresa: precisa teste de coerência com o trimestre anterior.
Resultado (2025, 144 PDFs): 51,8% → 68,8% dos valores iguais ao SIEST (71%
sem bancos); AT 87%, RL 83%, LLE 86%, LAIR 84%, Intang 91%. O que falta:
demonstrativo não lido (layouts: IMBEL, CBTU, EBC, EPE anuais, Codern, CDC,
DFC ausente em várias), escaneados (OCR), Balanço sem linhas de total
(Ceasaminas — precisa somar itens), subvenção embutida na receita sem linha
própria (NUCLEP), bancos (Caixa/BNDES: leitura parcial; BNDES precisa da série
BR GAAP, não IFRS), receita bruta (33%), dívida (42%).

### Gravação dos informes e indicadores (desde 01/12/2026)

- `demonstrativos/cvm.py` — contas-chave dos CSVs da CVM (leiaute padrão e
  de bancos), achadas pelo nome dentro do demonstrativo. Validado no SIEST
  2025: Telebras 160 iguais/0 diferentes, Petrobras 143/16 (convenções: PLR
  acima do LAIR e variação cambial bruta na receita financeira do SIEST),
  BNB/BASA ~todas. Subvenção sem linha na DRE: vem da DVA e sai do LARF/FCO
  (Telebras). **BB fora**: o CSV da CVM é o consolidado IFRS e o "GRUPO BB"
  do SIEST é BR GAAP (mesma regra do BNDES).
- `demonstrativos/contas_informes.py` — PDFs (leitor + mapear) e CSVs da CVM
  → `contas_informes.csv` na pasta da rede (substitui por ora a tabela
  `estatais_informes`). Cache das linhas lidas em `_cache_linhas` (só PDFs
  novos são lidos). Rodada de 01/12: 220 documentos; 2026 = 29 empresas no
  1T, 24 no 2T, 7 no 3T.
- `benchmark_cvm.py` — DFP da CVM 2023–2025 de todas as companhias abertas
  não financeiras (~650/ano) → `data/processed/benchmark_cvm_contas.csv`,
  base dos limiares brasileiros.
- `indicadores_estatais.py` — série 2008–2026 (SIEST anual 6 dígitos +
  SIEST trimestral 2025 + prévia dos informes onde não há SIEST), fluxos em
  12 meses, painel aprovado em 01/12/2026 com escalas de risco FMI e BR.
  Saída em xlsx/csv (`--saida`); a do texto fica em
  `Desktop/Estatais_2/02_Dados/indicadores/`. Mapa de códigos de 6 dígitos
  conferido por identidades (AT = AC + ANC; despesas negativas; leiaute de
  bancos com financiamento na faixa 300000 e dividendos em 311000). LARF,
  resultado financeiro, subvenção e aportes só existem desde 2016; dividendos
  à União desde 2020. Basileia está no SIEST (971200; 590704000 em 2025; a
  Caixa 3T/4T2025 veio em escala errada). Conferência: fluxo fiscal líquido
  agregado 2025 = R$ 13,65 bi (SEST: R$ 13,1 bi).

Próximas etapas: (1) continuar o leitor/mapeamento (layouts não lidos;
Codern/CDRJ/Ceasaminas sem SIEST 2025, sem referência para a checagem de
plausibilidade); (2) BNDES e BB em BR GAAP (sites de RI) para a prévia;
(3) BigQuery `estatais_informes` quando houver como manter a tabela;
(4) OCR (~25 escaneados) depois; (5) `pdfplumber` no Python da rede.

## Frente 2 — Macroeconomia (reestruturação em andamento)

**Status: backend COMPLETO (BCB, ANBIMA, IBGE) e no pipeline (24/09/2026) —
a página do Streamlit AINDA NÃO foi reescrita.**

Objetivo: reorganizar `01_Macroeconomia.py` por **fonte** de dado (BCB,
IBGE, ANBIMA) em vez de por tema. Foco atual do projeto.

O `python-bcb` **não é mais usado**: a 0.4.0 converte datas ISO do PTAX
para `7/13/2026`, que a API aceita mas responde vazio. PTAX e Focus chamam
a API Olinda direto via `requests`. Atenção: o servidor Olinda **não
decodifica `+` como espaço** — URLs de `$filter` montadas à mão com `%20`.

| Fonte | Tabela(s) | Status (validado em 24/09/2026) |
|---|---|---|
| SGS (BCB) | `banco_central_sgs` | ✅ `etl_bcb.py` diário, incremental (ver seção Carga incremental). Retry por bloco, série que falha mantém a versão anterior (antes sumia em silêncio — a Meta Selic tinha perdido 1999), corte de datas futuras (a 432 vinha projetada até o próximo Copom) |
| Focus (BCB) | `focus_expectativas_anuais`, `_mensais`, `focus_inflacao_12meses` | ✅ `etl_focus.py` diário, **incremental**: recoleta as 2 últimas semanas e mescla via `CREATE OR REPLACE TABLE` (staging guarda só a coleta do dia). `--completo` recarrega tudo. Idempotente (2ª execução = +0); valores do PDF 17/07 preservados. Estava parado em 17/07 |
| PTAX (BCB) | `ptax_cotacoes` (+ `_staging` com todos os boletins) | ✅ **Bug resolvido** — era o python-bcb (ver acima), não janela nem MM/DD. `etl_ptax.py` diário, incremental — últimos 10 dias; completo aos domingos (USD/EUR desde 2000, 1 chamada por moeda). Só boletim `Fechamento` exato, 1 linha por (moeda, data). Bate 100% com SGS 1 em 6.714 dias |
| ANBIMA (ETTJ) | `anbima_ettj` | ✅ diário, append incremental, 48 dias úteis contínuos desde 17/07/2026. `anbima_ettj_staging` guarda 25–29/mai (resto do que expirou) |
| IBGE (SIDRA) | `ibge_sidra` (formato longo, ~222 mil linhas) | ✅ `etl_ibge.py` diário, incremental — só baixa tabela com período novo (ver seção Carga incremental); tabela que falha mantém a versão anterior. API direta (sem `sidrapy` — ele não trata o limite de **50 mil valores por consulta**; o ETL fatia por período). 18 tabelas, códigos validados nos metadados: IPCA 1737 (geral desde 1979) e 7060 (457 aberturas desde 2020, com pesos), IPCA-15 3065, INPC 1736, PNAD mensal 6381/6441/8513/6318/6390/6392 (desocupação, subutilização, informalidade, população, rendimento e massa), PIM 8888, PMS 5906, PMC 8880/8881 (base 2022=100), PIB 1620/1621/5932/1846. Conferido: IPCA bate 100% com SGS 433/13522; pesos dos grupos somam 100 |

| Calendário | `calendario_divulgacoes` (~310 eventos) | ✅ `etl_calendario.py` diário, recarga completa, janela −400/+460 dias. **IBGE**: API `servicodados.ibge.gov.br/api/v3/calendario` (hora vem em UTC — convertida para Brasília; o IBGE só publica a agenda ~4 meses à frente). **BCB**: feeds iCalendar oficiais `bcb.gov.br/api/exportarics/sitebcb/agendaics?lista=...` (lista em `bcb.gov.br/acessoinformacao/calendariobc_ics`): Copom (reuniões até dez/2027, agrupadas em 1 evento no dia da decisão; atas), Focus, estatísticas fiscais, setor externo, crédito, macroeconômicas. Coluna `dado_no_monitor` liga o evento à tabela do BigQuery |

Colunas úteis para o front: PTAX tem `data` (dia) além de `dataHoraCotacao`;
Focus mantém os nomes camelCase da API (`Data` DATETIME, `DataReferencia`
STRING, `baseCalculo` 0/1). `ibge_sidra`: `data` = 1º dia do **último** mês do
período (trimestral 2026T2 → 2026-06-01; trimestre móvel mai-jun-jul → 2026-07-01);
filtrar por `tabela` + `variavel_codigo` (+ `categoria` quando houver).

SGS também tem (desde 24/09/2026) aberturas e núcleos do IPCA, meta de inflação,
Selic mensal e juros/ICC/spread do crédito — nomes conferidos no serviço
FachadaWSSGS do BCB e valores em 12 meses conferidos contra o RAF nº 113.

### Frontend — reformulação de `01_Macroeconomia.py` (em andamento)

Desenho baseado na leitura dos RAFs de 2026 (como a IFI usa os dados: mediana
do Focus como consenso, comparação PLOA × IFI × Focus, juro real ex-ante,
IPCA × média dos núcleos × meta, desemprego × participação, contribuições do PIB).
Estrutura por FONTE: Panorama | IBGE | Banco Central | ANBIMA | Calendário | Explorar.

Código: a página só monta as abas; cada aba é um módulo em
`frontend_dashboard/macro/` (`panorama.py`, `calendario.py`, `anbima.py`...),
com `catalogo.py` (todo código de série — nunca `str.contains` no nome),
`visual.py` (gráfico padrão IFI, pt-BR, fonte no rodapé, download Excel) e
`calculos.py` (acumulado 12m COMPOSTO — a página antiga somava; juro real).
Consultas em `query_engine.py` (funções `sql_*` + `carregar_em_paralelo`).

Status (25/09/2026): **página completa** — Panorama, IBGE, Banco Central, ANBIMA,
Calendário e Explorar e baixar.
- Explorar e baixar: (1) catálogo pesquisável de ~2.240 séries (SGS, SIDRA, PTAX)
  → seleção de até 40, gráfico e download da série COMPLETA (Excel largo +
  metadados, CSV largo/longo); (2) Focus com filtros, semanal ou diário; (3) bases
  completas de qualquer tabela. CSV sempre com ';' e vírgula decimal (Excel pt-BR).
  Focus anual (~1,06 mi linhas) passa do limite do Excel → só CSV zip (~13 MB);
  leva ~2,5 min para sair do BigQuery (o Python da rede não tem
  google-cloud-bigquery-storage) — arquivo pronto fica em cache 1h.
- Gráficos: legenda SEMPRE abaixo do gráfico; nunca passar `title=None` ao Plotly
  (ele escreve "undefined"). Verificação visual: exportar a figura para HTML e
  fotografar com o Edge headless (`msedge --headless=new --screenshot=...`).
- BCB: quadro no formato do Relatório Focus (há 4 sem./1 sem./hoje, ▲▼= com
  semanas seguidas, comparação de SEXTA a sexta — o Focus tem posição DIÁRIA),
  seletor de data (reproduz o "Focus de 04/09" do RAF 116 — conferido), evolução
  da mediana, IPCA esperado 12m; Selic + juro real ex-ante/ex-post + decisões do
  Copom; crédito; PTAX; IBC-Br.
- IBGE: IPCA × média de 5 núcleos (EX0, EX3, MS, DP, P55) × meta com intervalo;
  aberturas 12m; contribuição dos grupos no mês (soma = índice geral, conferido);
  IPCA-15/INPC; desemprego × participação; informalidade/subutilização; rendimento
  e massa real; PIM/PMS/PMC; PIB com contribuições em 4 tri (`contribuicoes_pib`,
  até 0,1 p.p. da Tab. 2 do RAF 113).
Desempenho: abas "preguiçosas" (`st.tabs(on_change="rerun")` + `.open`, Streamlit
1.56 da rede) — só a aba aberta consulta o BigQuery; consultas de cada aba em
paralelo e com cache de 1h. A abertura do Dashboard.bat leva ~1-2 min só
importando bibliotecas do Python da rede (`U:\softwares\python_313`) — custo
pré-existente, independe da página.
Teste: `streamlit.testing.v1.AppTest` com o Python da rede; trocar aba via
`at.session_state["abas_macro"] = "🇧🇷 IBGE"` (sub-abas: `abas_bcb`, `abas_ibge`).

1º run do Actions com o código novo (25/09/2026): **todos os passos gravaram**
— SGS, PTAX, Focus, ANBIMA, IBGE (já com o IPCA-15 do dia) e calendário. BCB
(api e Olinda) e IBGE (SIDRA e calendário) aceitam o IP do GitHub. O run revelou
que o fracionado do SGS começava em 1995 e perdia 1990–1994 do PIB mensal quando
o download completo falhava — corrigido (séries diárias seguem começando em
1995 de propósito: pré-Real).

### Carga incremental (desde 25/09/2026)

Objetivo: menos requisições às APIs e execução mais rápida, SEM perder revisões.
Regra geral: dado não revisado → só o trecho novo; dado revisado → série/tabela
inteira, mas só quando sai período novo; domingo → carga completa de tudo.

| ETL | Dia comum | Domingo / `--completo` |
|---|---|---|
| `etl_bcb.py` (SGS) | diárias: últimos 30 dias; mensais não revisadas: últimos 3 meses; revisadas (IBC-Br, crédito, PIB mensal): inteiras — em ambos os casos só se um mês novo já pode ter saído, senão nem consulta; 4390 (mês parcial): todo dia | todas inteiras |
| `etl_ibge.py` | pula a tabela se o período seguinte ainda é impossível; senão pergunta ao IBGE o último período (1 req.) e só baixa a tabela INTEIRA se houver período novo | todas as 19 |
| `etl_ptax.py` | últimos 10 dias por moeda | histórico desde 2000 |
| `etl_focus.py` / `etl_anbima.py` | já eram incrementais (sem revisão) | idem |

- Gravação: `utils.mesclar_incremento(df, dataset, tabela, condição)` —
  `CREATE OR REPLACE TABLE t AS SELECT * FROM t WHERE NOT IFNULL(cond, FALSE)
  UNION ALL incremento` (sem DML; atômico; confere contagem; **reinicia a
  expiração de 60 dias**). O `IFNULL` é essencial: sem ele, condição NULL
  apagaria linhas. Série/tabela que falha simplesmente não é tocada.
- "Período seguinte possível": mensal só a partir do mês seguinte ao fim do
  período (exceções com defasagem zero: IPCA-15 no IBGE, IGP-M no SGS).
- IBGE usa o próprio IBGE (endpoint /periodos) como sinal, não o calendário:
  divulgações podem ser adiadas e o ETL não depende do etl_calendario.py.
- Medido em 25/09: SGS 12 requisições/34 s (antes ~55/4 min); IBGE 11
  requisições pequenas/8 s sem período novo (antes ~60/1 min); PTAX 2/2 s.
- `.yml`: passo "Definir modo de carga" → `$MODO_CARGA` = `--completo` aos
  domingos (horário de Brasília) ou no disparo manual com `carga_completa=true`.

**Pendente:** desde 22/10/2026 o IBGE (SIDRA e calendário) não responde aos IPs
do GitHub Actions — todo request dá timeout; da rede do IFI responde em <1 s.
Provisório (10/11/2026): ETL 8 e 9 com `continue-on-error` + `timeout-minutes: 10`
no `.yml` (o run não falha mais por eles). `ibge_sidra` e `calendario_divulgacoes`
ficam parados até rodar `etl_ibge.py` / `etl_calendario.py` fora do GitHub.
Os `explorar_*.py` em `frontend_dashboard/pages/` são scripts de teste que
aparecem como páginas no menu — tirar de lá.

## Frente 3 — Social (Bolsa Família / CadÚnico / Auxílio Brasil)

**Status: PROBLEMA ATIVO, não resolvido — apenas contornado.**

- `etl_social.py` busca Bolsa Família/CadÚnico ao vivo de
  `aplicacoes.mds.gov.br`, diário, `if_exists='replace'`.
- `etl_historico_pab_ae.py` reanexa (`append`) o histórico do Auxílio
  Brasil (programa extinto) depois do replace acima. Reescrito pra ler
  de `backend_etl/data/historico_auxilio_brasil_congelado.csv` (estático)
  em vez de buscar da web, porque a fonte original bloqueava o GitHub
  Actions.
- `congelar_historico_pab.py` gerou esse CSV — ferramenta de uso único,
  não roda no pipeline automático.
- **`etl_social.py` continua bloqueado no GitHub Actions** — mesmo erro
  de conexão do Auxílio Brasil, mas essa fonte não pode ser "congelada"
  (dado vivo, muda todo mês). Aplicamos `continue-on-error: true` no
  `.yml` só pra não travar os ETLs seguintes — **isso não é correção**,
  é só evitar que quebre o resto do pipeline. A tabela
  `base_consolidada_pbf_cadun` está sem atualizar de verdade.
- Hipótese: bloqueio de IP de datacenter (faixa do GitHub Actions),
  afetando múltiplos domínios `.gov.br` — não um site específico fora
  do ar.
- Rotas não tentadas: cabeçalhos de User-Agent tipo navegador (como o
  `etl_anbima.py` já faz), ou runner auto-hospedado na rede da IFI.

## Regras de trabalho aprendidas nesse projeto

- **Nunca assumir um código de rubrica/série/coluna sem validar contra
  dado real primeiro.** Vários bugs nesse projeto vieram de códigos
  plausíveis mas errados (AFAC, dólar compra/venda, Selic anualizada).
- **Testar volume pequeno antes de coletar histórico completo.** O
  `etl_focus.py` quebrou por timeout porque tentamos o histórico inteiro
  sem testar antes.
- **Quando uma API "retorna vazio", chamar a URL crua antes de culpar a
  API.** O bug do PTAX era da biblioteca wrapper, não do BCB.
- **Nenhuma carga reseta a expiração do Sandbox** — só recriar a tabela.
  Toda tabela depende do renovador; conferir que ele varre o dataset.
- **Scripts de ETL saem com código 1 em falha** (macro, desde 24/09/2026)
  e cada passo do `.yml` tem `if: always()`: o run fica vermelho no GitHub,
  mas os ETLs seguintes rodam.
- **Rodar ETLs de rede sempre localmente, nunca em ambiente de nuvem**
  (VM do GitHub Actions, ou execução em nuvem do Claude Code) — sites
  `.gov.br` têm bloqueado repetidamente faixas de IP de datacenter.
- **Diferenciar "contornado" de "resolvido"** ao reportar status —
  `continue-on-error` e workarounds temporários devem ficar marcados
  como pendência real, não como problema fechado.
