import pandas as pd
from google.oauth2 import service_account
from google.cloud import bigquery
import os
import sys
import logging
from pathlib import Path

# --- CONFIGURAÇÕES GLOBAIS ---
# ID oficial do projeto IFI no Google Cloud [cite: 50]
PROJECT_ID = '294242506105' 

# Configuração de Logging Profissional 
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def encontrar_arquivo_projeto(nome_arquivo):
    """
    Localizador de Credenciais: Sobe níveis de diretório para encontrar o arquivo.
    Permite que scripts rodem de qualquer pasta (Backend ou Frontend)[cite: 76].
    """
    caminho_atual = Path(os.getcwd()).resolve()
    for diretorio in [caminho_atual] + list(caminho_atual.parents):
        arquivo_teste = diretorio / nome_arquivo
        if arquivo_teste.exists():
            return str(arquivo_teste)
    return None

def get_credentials():
    """
    Autentica no Google Cloud de forma híbrida[cite: 77].
    Prioridade: 1. Streamlit Secrets (Nuvem) | 2. Env Var (GitHub) | 3. JSON (Local)
    """
    # 1. TENTA STREAMLIT SECRETS (Ambiente de Produção/Dashboard)
    # Importação 'preguiçosa' para não quebrar o ETL no GitHub Actions
    if 'streamlit' in sys.modules or os.getenv('STREAMLIT_SERVER_PORT'):
        try:
            import streamlit as st
            if "gcp_service_account" in st.secrets:
                creds_dict = dict(st.secrets["gcp_service_account"])
                return service_account.Credentials.from_service_account_info(creds_dict)
        except Exception:
            pass

    # 2. TENTA VARIÁVEL DE AMBIENTE (Ambiente de Automação/GitHub Actions)
    env_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
    if env_path and os.path.exists(env_path):
        return service_account.Credentials.from_service_account_file(env_path)

    # 3. FALLBACK PARA ARQUIVO LOCAL (Ambiente de Desenvolvimento/Spyder)
    # Busca o service_account.json na raiz do projeto [cite: 43, 76]
    caminho_local = encontrar_arquivo_projeto('service_account.json')
    if caminho_local:
        return service_account.Credentials.from_service_account_file(caminho_local)

    raise FileNotFoundError("❌ Nenhuma fonte de credenciais do BigQuery foi encontrada (Secrets, Env ou JSON).")

def get_bq_client():
    """
    Retorna o cliente nativo do BigQuery para controle fino de Schema[cite: 79, 80].
    """
    credentials = get_credentials()
    return bigquery.Client(credentials=credentials, project=PROJECT_ID)

def subir_para_bigquery(df, dataset, tabela, if_exists='replace'):
    """
    Função genérica para cargas simples usando Pandas to_gbq[cite: 78].
    """
    try:
        credentials = get_credentials()
        destination = f"{dataset}.{tabela}"
        
        logger.info(f"🚀 Iniciando upload de {len(df)} linhas para {destination}...")
        
        df.to_gbq(
            destination_table=destination,
            project_id=PROJECT_ID,
            credentials=credentials,
            if_exists=if_exists
        )
        logger.info(f"✅ Sucesso! Tabela {tabela} atualizada.")
        return True

    except Exception as e:
        erro_msg = f"❌ Erro ao subir dados para o BigQuery: {e}"
        logger.error(erro_msg)
        
        # Só tenta mostrar erro no Streamlit se estivermos rodando o dashboard
        if 'streamlit' in sys.modules:
            import streamlit as st
            st.error(erro_msg)
        return False


# Tipos do esquema (API) → tipos do SQL padrão, para os CASTs da mescla
_TIPOS_SQL = {'FLOAT': 'FLOAT64', 'INTEGER': 'INT64', 'BOOLEAN': 'BOOL'}


def mesclar_incremento(df, dataset, tabela, condicao_substituir):
    """
    Carga incremental no BigQuery Sandbox (sem DML): substitui na tabela as
    linhas que atendem a `condicao_substituir` (SQL) pelas linhas de `df`:

        tabela = tabela WHERE NOT condição  UNION ALL  df

    feito com CREATE OR REPLACE TABLE, numa instrução só (atômica). Recriar a
    tabela também reinicia a expiração de 60 dias do Sandbox. Se a tabela não
    existe, faz a carga inicial. Confere a contagem de linhas ao final.

    `df` é gravado antes em `<tabela>_incremento` (apagada após o sucesso;
    fica para diagnóstico se algo falhar).
    """
    from google.api_core.exceptions import NotFound

    if df is None or df.empty:
        logger.info(f"   {tabela}: nada novo para gravar.")
        return True

    client = get_bq_client()
    final = f"{PROJECT_ID}.{dataset}.{tabela}"
    try:
        esquema = client.get_table(final).schema
    except NotFound:
        logger.info(f"   {tabela} não existe — carga inicial.")
        return subir_para_bigquery(df, dataset, tabela, if_exists='replace')

    nome_inc = f"{tabela}_incremento"
    if not subir_para_bigquery(df, dataset, nome_inc, if_exists='replace'):
        return False
    inc = f"{PROJECT_ID}.{dataset}.{nome_inc}"

    try:
        colunas_inc = {c.name for c in client.get_table(inc).schema}
        extras = colunas_inc - {c.name for c in esquema}
        if extras:
            logger.warning(f"   Colunas fora do esquema de {tabela}, ignoradas: {sorted(extras)}")

        sel_final = ", ".join(f"`{c.name}`" for c in esquema)
        sel_inc = ", ".join(
            f"CAST({'`' + c.name + '`' if c.name in colunas_inc else 'NULL'} "
            f"AS {_TIPOS_SQL.get(c.field_type, c.field_type)}) AS `{c.name}`"
            for c in esquema
        )
        # IFNULL: sem ele, uma condição que dá NULL (ex.: comparação com coluna
        # nula) faria NOT NULL = NULL e a linha sumiria da tabela.
        substituir = f"IFNULL(({condicao_substituir}), FALSE)"

        def contar(where=""):
            return list(client.query(f"SELECT COUNT(*) AS n FROM `{final}` {where}").result())[0].n

        n_antes, n_sai = contar(), contar(f"WHERE {substituir}")
        client.query(f"""
            CREATE OR REPLACE TABLE `{final}` AS
            SELECT {sel_final} FROM `{final}` WHERE NOT {substituir}
            UNION ALL
            SELECT {sel_inc} FROM `{inc}`
        """).result()
        n_depois = contar()
    except Exception as e:
        logger.error(f"   ❌ Falha ao mesclar {tabela}: {e}")
        return False

    esperado = n_antes - n_sai + len(df)
    if n_depois != esperado:
        logger.critical(f"   ❌ {tabela}: {n_depois:,} linhas após a mescla, esperado {esperado:,}. "
                        f"Incremento preservado em {nome_inc}.")
        return False

    client.delete_table(inc)
    logger.info(f"   ✅ {tabela}: {n_sai:,} linha(s) substituída(s) por {len(df):,} → {n_depois:,} no total")
    return True