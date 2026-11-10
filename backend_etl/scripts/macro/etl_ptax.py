"""
ETL: PTAX (Câmbio Institucional) — BCB
=========================================
Fonte: API Olinda do BCB, função CotacaoMoedaPeriodo, chamada direto via
requests (sem python-bcb). Moedas: USD, EUR (decidido em 22/07/2026).

Diagnóstico do "bug do PTAX" (24/09/2026):
  - A API em si funciona: devolve o histórico inteiro (2000 → hoje, ~65 mil
    linhas por moeda, todos os boletins) numa chamada só.
  - O problema era o python-bcb 0.4.0: ele converte datas ISO
    ('2026-07-13' ou date()) para '7/13/2026', formato que a API aceita
    sem erro mas responde com lista VAZIA. Por isso a dependência saiu.
  - Formato exigido pela API: 'MM-DD-AAAA', entre aspas simples, na URL.
    O servidor NÃO decodifica '+' como espaço — a URL é montada à mão.

Boletins: a tabela final guarda só o boletim de "Fechamento" (igualdade
exata). Até 30/06/2011 a API também devolve "Fechamento Interbancário",
que o filtro antigo (.str.contains) deixava passar — 2 linhas por dia.
Em 23/04/2025 o BCB publicou o Fechamento duas vezes (valores idênticos),
por isso a deduplicação é por (moeda, data), mantendo o último horário.

Carga INCREMENTAL (desde 25/09/2026): recoleta só os últimos JANELA_DIAS dias
de cada moeda (1 requisição pequena por moeda, em vez de 26 anos) e substitui
esse trecho na tabela final e na staging. A PTAX não é revisada. `--completo`
baixa o histórico inteiro (rede de segurança semanal e primeira carga).
Gravação via utils.mesclar_incremento (sem DML — Sandbox).

Como usar:
    python etl_ptax.py              (incremental)
    python etl_ptax.py --completo   (histórico inteiro)
"""

import sys
import time
import argparse
import logging
from pathlib import Path
from datetime import date

import pandas as pd
import requests

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    datefmt='%H:%M:%S'
)
logger = logging.getLogger(__name__)

try:
    BASE_DIR = Path(__file__).resolve().parent.parent
except NameError:
    import os
    BASE_DIR = Path(os.getcwd()) / 'backend_etl' / 'scripts'

if str(BASE_DIR) not in sys.path:
    sys.path.append(str(BASE_DIR))

try:
    import utils
except ImportError as e:
    logger.critical(f"Módulo não encontrado: {e}")
    sys.exit(1)

DATASET_ID = 'dados_macroeconomicos'
TABELA_FINAL = 'ptax_cotacoes'
TABELA_STAGING = 'ptax_cotacoes_staging'
MOEDAS = ['USD', 'EUR']
DATA_INICIO_HISTORICO = date(2000, 1, 1)
JANELA_DIAS = 10
TIMEOUT = 180
MAX_RETRIES = 3

URL_PERIODO = (
    "https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/"
    "CotacaoMoedaPeriodo(moeda=@moeda,dataInicial=@dataInicial,"
    "dataFinalCotacao=@dataFinalCotacao)"
)


# ==============================================================================
# COLETA
# ==============================================================================
def buscar_periodo(moeda: str, ini: date, fim: date) -> pd.DataFrame:
    """Uma chamada à API para [ini, fim]. Levanta exceção se todas as tentativas falharem."""
    url = (
        f"{URL_PERIODO}?@moeda='{moeda}'"
        f"&@dataInicial='{ini:%m-%d-%Y}'"
        f"&@dataFinalCotacao='{fim:%m-%d-%Y}'"
        f"&$format=json"
    )
    for tentativa in range(1, MAX_RETRIES + 1):
        try:
            resp = requests.get(url, timeout=TIMEOUT)
            resp.raise_for_status()
            return pd.DataFrame(resp.json()['value'])
        except (requests.exceptions.RequestException, ValueError, KeyError) as e:
            logger.warning(f"  {moeda} {ini}..{fim}: tentativa {tentativa}/{MAX_RETRIES} falhou — {e}")
            if tentativa == MAX_RETRIES:
                raise
            time.sleep(5 * tentativa)


def coletar_moeda(moeda: str) -> pd.DataFrame:
    """Histórico inteiro numa chamada; se falhar, cai para coleta ano a ano."""
    hoje = date.today()
    logger.info(f"Coletando {moeda} ({DATA_INICIO_HISTORICO} → {hoje})...")

    try:
        df = buscar_periodo(moeda, DATA_INICIO_HISTORICO, hoje)
        logger.info(f"  ✅ Coleta única: {len(df):,} linha(s)")
        return df
    except Exception:
        logger.warning("  ⚠️  Coleta única falhou — tentando ano a ano...")

    partes = []
    for ano in range(DATA_INICIO_HISTORICO.year, hoje.year + 1):
        fim = date(ano, 12, 31) if ano < hoje.year else hoje
        try:
            partes.append(buscar_periodo(moeda, date(ano, 1, 1), fim))
        except Exception:
            # Um ano faltando corromperia a recarga completa — aborta a moeda
            logger.error(f"  ❌ {moeda} {ano}: falhou em todas as tentativas — abortando {moeda}.")
            return pd.DataFrame()

    df = pd.concat(partes, ignore_index=True)
    logger.info(f"  ✅ Coleta ano a ano: {len(df):,} linha(s)")
    return df


# ==============================================================================
# TRATAMENTO E VALIDAÇÃO
# ==============================================================================
def filtrar_fechamento(df_bruto: pd.DataFrame) -> pd.DataFrame:
    """Só boletim de Fechamento, uma linha por (moeda, data)."""
    df = df_bruto[df_bruto['tipoBoletim'].str.strip() == 'Fechamento'].copy()
    df['data'] = df['dataHoraCotacao'].dt.normalize()

    df = df.sort_values('dataHoraCotacao')
    n_antes = len(df)
    df = df.drop_duplicates(subset=['moeda', 'data'], keep='last')
    if n_antes > len(df):
        logger.info(f"{n_antes - len(df):,} fechamento(s) repetido(s) no mesmo dia removido(s)")

    colunas = ['data', 'moeda', 'cotacaoCompra', 'cotacaoVenda',
               'paridadeCompra', 'paridadeVenda', 'dataHoraCotacao', 'tipoBoletim']
    return df[colunas].sort_values(['moeda', 'data']).reset_index(drop=True)


def validar(df_final: pd.DataFrame) -> bool:
    ok = True
    for moeda in MOEDAS:
        d = df_final[df_final['moeda'] == moeda]
        if d.empty:
            logger.error(f"  ❌ {moeda}: nenhuma linha na tabela final.")
            ok = False
            continue
        anos = d['data'].dt.year.nunique()
        esperado = date.today().year - DATA_INICIO_HISTORICO.year + 1
        atraso = (pd.Timestamp(date.today()) - d['data'].max()).days
        logger.info(f"  {moeda}: {len(d):,} dias | {d['data'].min():%Y-%m-%d} → "
                    f"{d['data'].max():%Y-%m-%d} | {anos}/{esperado} anos")
        if anos < esperado:
            logger.error(f"  ❌ {moeda}: faltam anos na série.")
            ok = False
        if atraso > 7:
            logger.error(f"  ❌ {moeda}: última cotação tem {atraso} dias.")
            ok = False
    return ok


# ==============================================================================
# PONTO DE ENTRADA
# ==============================================================================
def ultimas_datas():
    """{moeda: última data gravada}; {} se a tabela não existe; None se a leitura falhar."""
    from google.api_core.exceptions import NotFound
    sql = f"SELECT moeda, MAX(data) AS ultima FROM `{utils.PROJECT_ID}.{DATASET_ID}.{TABELA_FINAL}` GROUP BY moeda"
    try:
        df = utils.get_bq_client().query(sql).to_dataframe()
    except NotFound:
        return {}
    except Exception as e:
        logger.warning(f"Não foi possível ler o estado atual da tabela ({e}).")
        return None
    return {m: pd.Timestamp(d) for m, d in zip(df['moeda'], df['ultima'])}


def executar(completo: bool = False) -> bool:
    logger.info("=" * 60)
    logger.info(f"ETL PTAX — Câmbio Institucional (BCB) | modo {'COMPLETO' if completo else 'incremental'}")
    logger.info("=" * 60)

    hoje = date.today()
    estado = ultimas_datas()
    if estado is None:
        logger.warning("Sem o estado atual, seguindo em modo completo.")
        completo, estado = True, {}

    partes, cortes = [], {}
    for moeda in MOEDAS:
        ultima = estado.get(moeda)
        if completo or ultima is None:
            df_moeda = coletar_moeda(moeda)
            cortes[moeda] = None
        else:
            corte = (ultima - pd.Timedelta(days=JANELA_DIAS)).date()
            logger.info(f"Coletando {moeda} desde {corte} (última gravada: {ultima:%Y-%m-%d})...")
            try:
                df_moeda = buscar_periodo(moeda, corte, hoje)
            except Exception:
                df_moeda = pd.DataFrame()
            cortes[moeda] = corte
        if df_moeda.empty:
            logger.error(f"❌ {moeda}: coleta vazia ou com erro — nada foi gravado no BigQuery.")
            return False
        df_moeda['moeda'] = moeda
        partes.append(df_moeda)

    df_bruto = pd.concat(partes, ignore_index=True)
    df_bruto['dataHoraCotacao'] = pd.to_datetime(df_bruto['dataHoraCotacao'])
    df_final = filtrar_fechamento(df_bruto)

    if completo or not estado:
        if not validar(df_final):
            logger.error("❌ Validação falhou — nada foi gravado no BigQuery.")
            return False
    else:
        for moeda in MOEDAS:
            d = df_final[df_final['moeda'] == moeda]
            if d.empty or d['data'].max() < estado[moeda]:
                logger.error(f"❌ {moeda}: resposta termina antes do já gravado — nada foi gravado.")
                return False
        if all(df_final[df_final['moeda'] == m]['data'].max() <= estado[m] for m in MOEDAS):
            logger.info("Nenhuma cotação nova — tabelas não foram alteradas.")
            return True

    def condicao(coluna: str) -> str:
        return " OR ".join(f"moeda = '{m}'" if c is None else f"(moeda = '{m}' AND {coluna} >= DATETIME '{c}')"
                           for m, c in cortes.items())

    logger.info(f"Final (só Fechamento): {len(df_final):,} linha(s) | staging (todos os boletins): {len(df_bruto):,}")
    ok = (utils.mesclar_incremento(df_final, DATASET_ID, TABELA_FINAL, condicao('data'))
          and utils.mesclar_incremento(df_bruto, DATASET_ID, TABELA_STAGING, condicao('dataHoraCotacao')))

    logger.info("✅ ETL PTAX concluído." if ok else "❌ ETL PTAX terminou com falhas.")
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ETL PTAX (BCB)")
    parser.add_argument("--completo", action="store_true", help="Baixa o histórico inteiro.")
    sys.exit(0 if executar(completo=parser.parse_args().completo) else 1)
