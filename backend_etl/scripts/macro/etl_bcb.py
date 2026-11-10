"""
ETL: Séries do SGS (Banco Central) → dados_macroeconomicos.banco_central_sgs
==============================================================================
Carga INCREMENTAL (desde 25/09/2026). Para cada série, o ETL olha a última
data já gravada e decide:

  - diárias (dólar, Meta Selic, Selic efetiva): recoleta só os últimos
    JANELA_DIARIAS_DIAS dias (1 requisição, em vez de ~7 blocos de 5 anos);
  - mensais NÃO revisadas (IPCA, aberturas, núcleos, IGP-M): recoleta os
    últimos JANELA_MENSAIS_MESES meses — mas só quando um mês novo já pode
    ter sido publicado; antes disso, nem consulta a API;
  - mensais REVISADAS (IBC-Br, crédito, PIB mensal): série inteira, e só
    quando sai um mês novo — a divulgação revisa o histórico (no IBC-Br com
    ajuste sazonal, a série toda), então não basta anexar o mês novo;
  - Selic acumulada no mês (4390): o mês corrente é parcial e muda todo dia;
  - anual (meta de inflação): só na virada do ano.

`--completo` recoleta tudo (rede de segurança semanal no pipeline e primeira
carga). Série que falha não é tocada: continua a versão anterior.
A gravação usa utils.mesclar_incremento (sem DML — Sandbox).

Como usar:
    python etl_bcb.py              (incremental — o que roda no dia a dia)
    python etl_bcb.py --completo   (recarga de todas as séries)
"""

import sys
import os
import time
import argparse
import requests
import pandas as pd
import warnings
import logging
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Optional, Tuple

# ==============================================================================
# 1. CONFIGURAÇÃO DE LOGS E AMBIENTE
# ==============================================================================
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger(__name__)

try:
    BASE_DIR = Path(__file__).resolve().parent.parent
except NameError:
    BASE_DIR = Path(os.getcwd()).parent if 'macro' in os.getcwd() else Path(os.getcwd()) / 'backend_etl' / 'scripts'

if str(BASE_DIR) not in sys.path:
    sys.path.append(str(BASE_DIR))

try:
    import utils
    import transformations as tr
except ImportError:
    logger.critical(f"Módulo 'utils.py' não encontrado em: {BASE_DIR}")
    sys.exit(1)

warnings.filterwarnings("ignore")

# ==============================================================================
# 2. CONSTANTES
# ==============================================================================
DATASET_ID = 'dados_macroeconomicos'
TABELA_ID = 'banco_central_sgs'
TIMEOUT_SECONDS = 30
MAX_RETRIES = 3
# Início do download fracionado (usado sempre nas séries diárias — a API limita
# a 10 anos por consulta — e como plano B nas demais):
#  - séries DIÁRIAS começam em 1995 de propósito: antes do Plano Real, dólar e
#    Selic estão em moedas/regimes antigos (ex.: dólar = 2.828,00 em 1984);
#  - as demais começam em 1980, antes da série mais antiga. Em 25/09/2026, no
#    GitHub Actions, o download completo do PIB mensal (4380) falhou, o
#    fracionado começou em 1995 e 1990–1994 se perderam.
# Blocos anteriores ao início da série voltam vazios (404), sem custo relevante.
START_YEAR_CHUNKING = 1980
START_YEAR_CHUNKING_DIARIAS = 1995
CHUNK_SIZE_YEARS = 5
URL_SGS = "https://api.bcb.gov.br/dados/serie/bcdata.sgs.{codigo}/dados?formato=json"

# Carga incremental
JANELA_DIARIAS_DIAS = 30
JANELA_MENSAIS_MESES = 3
SERIES_DIARIAS = {'1', '432', '1178'}
SERIES_ANUAIS = {'13521'}
SERIES_PARCIAIS = {'4390'}                  # mês corrente parcial, muda todo dia
SERIES_DEFASAGEM_ZERO = {'189'}             # IGP-M sai no fim do próprio mês de referência
SERIES_REVISADAS = {'24363', '24364', '4380', '20714', '20715', '20716', '25351', '20783'}

# Códigos conferidos contra o nome oficial no SGS (serviço FachadaWSSGS) em
# 24/09/2026. Aberturas e núcleos do IPCA também conferidos contra os valores
# em 12 meses citados no RAF nº 113 (jun/2026) — bateram todos.
SERIES_SGS: Dict[str, str] = {
    # --- Inflação ---
    '433': 'IPCA - Mensal (%)',
    '13522': 'IPCA - Acumulado 12 meses (%)',
    '13521': 'Meta para a inflação (%)',
    '189': 'IGP-M - Mensal (%)',
    # Aberturas do IPCA (var. % mensal)
    '11428': 'IPCA - Itens livres (%)',
    '4449': 'IPCA - Administrados (%)',
    '27864': 'IPCA - Alimentação no domicílio (%)',
    '27863': 'IPCA - Industriais (%)',
    '10844': 'IPCA - Serviços (%)',
    '10841': 'IPCA - Bens não duráveis (%)',
    '10842': 'IPCA - Bens semiduráveis (%)',
    '10843': 'IPCA - Bens duráveis (%)',
    # Núcleos do IPCA (var. % mensal)
    '11427': 'IPCA - Núcleo EX0 (%)',
    '16121': 'IPCA - Núcleo EX1 (%)',
    '27838': 'IPCA - Núcleo EX2 (%)',
    '27839': 'IPCA - Núcleo EX3 (%)',
    '4466': 'IPCA - Núcleo MS - médias aparadas com suavização (%)',
    '11426': 'IPCA - Núcleo MA - médias aparadas sem suavização (%)',
    '16122': 'IPCA - Núcleo DP - dupla ponderação (%)',
    '28750': 'IPCA - Núcleo P55 - percentil 55 (%)',
    '28751': 'IPCA - Núcleo EX-FE - ex-alimentação e energia (%)',
    # --- Juros ---
    '432': 'Meta Selic (% a.a.)',
    '1178': 'Taxa Selic Efetiva (% a.a.)',
    '4390': 'Selic acumulada no mês (% a.m.)',
    # --- Crédito ---
    '20714': 'Taxa média de juros do crédito - Total (% a.a.)',
    '20715': 'Taxa média de juros do crédito - Pessoas jurídicas (% a.a.)',
    '20716': 'Taxa média de juros do crédito - Pessoas físicas (% a.a.)',
    '25351': 'Indicador de Custo do Crédito - ICC (% a.a.)',
    '20783': 'Spread médio do crédito - Total (p.p.)',
    # --- Atividade e câmbio ---
    '24363': 'IBC-Br (Índice de Atividade Econômica)',
    '24364': 'IBC-Br (Com Ajuste Sazonal)',
    '1': 'Taxa de Câmbio - Livre (Dólar Venda)',
    '4380': 'PIB mensal - valores correntes'
}

# ==============================================================================
# 3. PLANEJAMENTO — o que buscar de cada série
# ==============================================================================
def planejar(codigo: str, ultima: Optional[pd.Timestamp], hoje: pd.Timestamp,
             completo: bool) -> Tuple[str, Optional[pd.Timestamp]]:
    """
    Retorna (ação, data de corte). Ações:
      'completa' — série inteira;  'janela' — a partir do corte;
      'pular'    — nenhum dado novo pode ter sido publicado ainda.
    """
    if completo or ultima is None:
        return 'completa', None
    if codigo in SERIES_DIARIAS:
        return 'janela', ultima - pd.Timedelta(days=JANELA_DIARIAS_DIAS)
    if codigo in SERIES_ANUAIS:
        return ('pular', None) if ultima.year >= hoje.year else ('completa', None)
    if codigo in SERIES_PARCIAIS:
        return 'janela', ultima - pd.DateOffset(months=JANELA_MENSAIS_MESES)

    # Mensal: o mês seguinte ao último gravado só pode existir depois de encerrado
    # (ou, para o IGP-M, a partir do próprio mês de referência).
    mes_atual = hoje.to_period('M').to_timestamp()
    proximo = ultima.to_period('M').to_timestamp() + pd.DateOffset(months=1)
    defasagem = 0 if codigo in SERIES_DEFASAGEM_ZERO else 1
    if proximo > mes_atual - pd.DateOffset(months=defasagem):
        return 'pular', None
    if codigo in SERIES_REVISADAS:
        return 'completa', None
    return 'janela', ultima - pd.DateOffset(months=JANELA_MENSAIS_MESES)


# ==============================================================================
# 4. EXTRAÇÃO E TRATAMENTO
# ==============================================================================
def fetch_bcb_chunk(codigo_sgs: str, data_ini: str, data_fim: str) -> Optional[pd.DataFrame]:
    """
    Realiza requisição de um período específico para a API do SGS, com retry.
    Retorna None se todas as tentativas falharem — diferente de um DataFrame
    vazio, que é resposta válida (período sem observações).
    """
    url = f"{URL_SGS.format(codigo=codigo_sgs)}&dataInicial={data_ini}&dataFinal={data_fim}"
    for tentativa in range(1, MAX_RETRIES + 1):
        try:
            response = requests.get(url, timeout=TIMEOUT_SECONDS)
            # 404 = série sem observações no período (ex: antes do início da série)
            if response.status_code == 404:
                return pd.DataFrame()
            response.raise_for_status()
            return pd.DataFrame(response.json())
        except (requests.exceptions.RequestException, ValueError) as e:
            logger.warning(f"   -> {data_ini}-{data_fim}: tentativa {tentativa}/{MAX_RETRIES} falhou ({e})")
            if tentativa < MAX_RETRIES:
                time.sleep(5 * tentativa)
    return None


def baixar_serie_completa(codigo_sgs: str) -> Optional[pd.DataFrame]:
    """
    Série inteira. Tenta uma consulta só; se a API recusar (séries diárias têm
    limite de 10 anos por consulta), baixa em blocos. Se qualquer bloco falhar,
    devolve None — nunca uma série com buraco.
    """
    try:
        response = requests.get(URL_SGS.format(codigo=codigo_sgs), timeout=TIMEOUT_SECONDS)
        # Códigos 400/406 indicam violação de janela de tempo (séries diárias) ou erro na query
        if response.status_code != 200:
            raise ValueError("API limit exceeded or error. Switching to chunking strategy.")
        return pd.DataFrame(response.json())
    except (ValueError, requests.exceptions.RequestException):
        inicio = START_YEAR_CHUNKING_DIARIAS if codigo_sgs in SERIES_DIARIAS else START_YEAR_CHUNKING
        logger.info(f"   -> Download fracionado ({inicio}-hoje)...")
        chunks: List[pd.DataFrame] = []
        ano_atual = datetime.now().year
        for ano_inicio in range(inicio, ano_atual + 1, CHUNK_SIZE_YEARS):
            ano_fim = min(ano_inicio + (CHUNK_SIZE_YEARS - 1), ano_atual)
            df_chunk = fetch_bcb_chunk(codigo_sgs, f"01/01/{ano_inicio}", f"31/12/{ano_fim}")
            if df_chunk is None:
                logger.error(f"   -> Falha no bloco {ano_inicio}-{ano_fim}.")
                return None
            chunks.append(df_chunk)
        return pd.concat(chunks, ignore_index=True)


def tratar_serie(df: pd.DataFrame, codigo_sgs: str, nome_indicador: str) -> pd.DataFrame:
    """Tipos, metadados e limpeza — igual para carga completa e incremental."""
    if df.empty:
        return pd.DataFrame()
    df['data'] = pd.to_datetime(df['data'], format='%d/%m/%Y', errors='coerce')
    if df['valor'].dtype == 'object':
        df['valor'] = df['valor'].str.replace(',', '.')
    df['valor'] = pd.to_numeric(df['valor'], errors='coerce')

    df['codigo_sgs'] = codigo_sgs
    df['nome_variavel'] = nome_indicador
    df['fonte'] = 'Banco Central (SGS)'
    df = tr.adicionar_metadados(df, fonte_dado='BCB - SGS')

    df = df.dropna(subset=['data', 'valor']).drop_duplicates()
    # A Meta Selic (432) vem projetada até a próxima reunião do Copom — corta no dia de hoje
    df = df[df['data'] <= pd.Timestamp.today().normalize()]
    return tr.normalizar_colunas(df)


def ultimas_datas() -> Optional[Dict[str, pd.Timestamp]]:
    """Última data gravada de cada série. {} se a tabela não existe; None se a leitura falhar."""
    from google.api_core.exceptions import NotFound
    sql = f"""
        SELECT codigo_sgs, MAX(data) AS ultima
        FROM `{utils.PROJECT_ID}.{DATASET_ID}.{TABELA_ID}`
        GROUP BY codigo_sgs
    """
    try:
        df = utils.get_bq_client().query(sql).to_dataframe()
    except NotFound:
        return {}
    except Exception as e:
        logger.warning(f"Não foi possível ler o estado atual da tabela ({e}).")
        return None
    return {c: pd.Timestamp(d) for c, d in zip(df['codigo_sgs'], df['ultima'])}


# ==============================================================================
# 5. EXECUÇÃO PRINCIPAL
# ==============================================================================
def main(completo: bool = False) -> bool:
    logger.info("=" * 60)
    logger.info(f"ETL SGS (BCB) | modo {'COMPLETO' if completo else 'incremental'}")
    logger.info("=" * 60)

    hoje = pd.Timestamp.today().normalize()
    estado = ultimas_datas()
    if estado is None:
        logger.warning("Sem o estado atual, seguindo em modo completo.")
        completo, estado = True, {}

    novos: List[pd.DataFrame] = []
    condicoes: List[str] = []
    falhas: List[str] = []
    contagem = {'completa': 0, 'janela': 0, 'pular': 0}

    for codigo, nome in SERIES_SGS.items():
        ultima = estado.get(codigo)
        acao, corte = planejar(codigo, ultima, hoje, completo)
        contagem[acao] += 1
        if acao == 'pular':
            continue

        logger.info(f"{nome} (SGS {codigo}) — {acao}"
                    + (f" desde {corte:%d/%m/%Y}" if corte is not None else ""))
        bruto = (baixar_serie_completa(codigo) if acao == 'completa'
                 else fetch_bcb_chunk(codigo, f"{corte:%d/%m/%Y}", f"{hoje:%d/%m/%Y}"))
        if bruto is None:
            falhas.append(codigo)
            continue
        df = tratar_serie(bruto, codigo, nome)

        # Nada além do que já está gravado → não reescreve (exceto série parcial e modo completo)
        novidade = ultima is None or (not df.empty and df['data'].max() > ultima)
        if not (completo or codigo in SERIES_PARCIAIS or novidade):
            logger.info("   -> sem dado novo.")
            continue
        if df.empty or (ultima is not None and df['data'].max() < ultima):
            logger.error(f"   -> resposta incompleta (termina antes do já gravado) — série mantida.")
            falhas.append(codigo)
            continue

        logger.info(f"   -> {len(df):,} obs. | {df['data'].min():%d/%m/%Y} a {df['data'].max():%d/%m/%Y}")
        novos.append(df)
        condicoes.append(f"codigo_sgs = '{codigo}'" if acao == 'completa'
                         else f"(codigo_sgs = '{codigo}' AND data >= DATETIME '{corte:%Y-%m-%d}')")

    logger.info(f"Plano: {contagem['completa']} completa(s), {contagem['janela']} por janela, "
                f"{contagem['pular']} sem consulta (nenhum dado novo possível).")

    sucesso = True
    if novos:
        sucesso = utils.mesclar_incremento(pd.concat(novos, ignore_index=True), DATASET_ID, TABELA_ID,
                                           " OR ".join(condicoes))
    else:
        logger.info("Nenhuma série com dado novo — tabela não foi alterada.")

    if falhas:
        logger.warning(f"Séries com falha (mantida a versão anterior): {falhas}")
    logger.info("✅ ETL SGS concluído." if sucesso and not falhas else "❌ ETL SGS terminou com falhas.")
    return sucesso and not falhas


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ETL SGS (Banco Central)")
    parser.add_argument("--completo", action="store_true", help="Recoleta todas as séries inteiras.")
    sys.exit(0 if main(completo=parser.parse_args().completo) else 1)
