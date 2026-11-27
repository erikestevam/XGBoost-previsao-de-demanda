#!/usr/bin/env python3
"""Cria e carrega o banco SQLite local do TCC de previsão de demanda."""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "tcc_demanda.db"
CSV_DIR = ROOT / "csv"
META_DIR = ROOT / "metadata" / "analise-ddl"
ANALYTICS_SCHEMA = ROOT / "database" / "schema_analytics.sql"

# A filial 1 e a fabrica. Mesmo quando o ERP chama a operacao de "venda",
# o movimento nao representa demanda do consumidor final.
FACTORY_OPERATION_RULES = {
    1: ("AJUSTE_ESTOQUE_ENTRADA", 1, 1),
    2: ("AJUSTE_ESTOQUE_SAIDA", 1, -1),
    4: ("COMPRA_ENTRADA", 1, 1),
    5: ("TRANSFERENCIA_SAIDA", 1, -1),
    6: ("PEDIDO_TRANSFERENCIA", 0, 0),
    7: ("DOCUMENTO_ENTRADA", 0, 0),
    8: ("DOCUMENTO_SAIDA", 0, 0),
    9: ("FRETE", 0, 0),
    10: ("TRANSFERENCIA_ENTRADA", 1, 1),
    11: ("TRANSFERENCIA_SAIDA", 1, -1),
    12: ("DEVOLUCAO_TRANSFERENCIA", 1, 1),
    13: ("DEVOLUCAO_COMPRA", 1, -1),
    14: ("ALMOXARIFADO_ENTRADA", 1, 1),
    15: ("CONSUMO_PRODUCAO", 1, -1),
    16: ("AJUSTE_ESTOQUE_SAIDA", 1, -1),
    17: ("AJUSTE_ESTOQUE_ENTRADA", 1, 1),
    18: ("REMESSA_CONSERTO", 1, -1),
    19: ("DESMONTAGEM_SAIDA", 1, -1),
    20: ("DESMONTAGEM_ENTRADA", 1, 1),
    21: ("REMESSA_CONSIGNACAO", 1, -1),
    22: ("RETORNO_CONSIGNACAO", 1, 1),
    23: ("ACERTO_CONSIGNACAO", 0, 0),
    24: ("PRODUCAO_ENTRADA", 1, 1),
    25: ("COMPRA_ENTRADA", 1, 1),
    26: ("REMESSA_INDUSTRIALIZACAO", 1, -1),
    27: ("RETORNO_INDUSTRIALIZACAO", 1, 1),
    28: ("PRODUCAO_ENTRADA", 1, 1),
    29: ("COMPRA_ENTRADA", 1, 1),
    30: ("COMPRA_ENTRADA", 1, 1),
    31: ("COMPRA_ENTRADA", 1, 1),
    32: ("REMESSA_CONSERTO", 1, -1),
    33: ("SERVICO_TOMADO", 0, 0),
    34: ("TRANSFERENCIA_SAIDA", 1, -1),
}

# As filiais 2 a 6 usam os mesmos codigos e nomes para as operacoes de varejo.
RETAIL_BRANCHES = (2, 3, 4, 5, 6)
STORE_OPERATION_RULES = {
    1: ("AJUSTE_ESTOQUE_ENTRADA", 1, 1, 0),
    2: ("AJUSTE_ESTOQUE_SAIDA", 1, -1, 0),
    5: ("VENDA", 1, -1, 1),
    10: ("TRANSFERENCIA_ENTRADA", 1, 1, 0),
    11: ("TRANSFERENCIA_SAIDA", 1, -1, 0),
    12: ("DEVOLUCAO_VENDA", 1, 1, -1),
    16: ("AJUSTE_BALANCO_SAIDA", 1, -1, 0),
    17: ("AJUSTE_BALANCO_ENTRADA", 1, 1, 0),
    21: ("REMESSA_CONSIGNACAO", 1, -1, 0),
    22: ("RETORNO_CONSIGNACAO", 1, 1, 0),
}

RAW_TABLES = (
    "EMPRESA", "FILIAL", "MOVIMENTO", "MOVIMENTOITENS",
    "NOTAFISCAL", "NOTAFISCALITENS", "PRODUTO", "CODIGOBARRAS",
    "MODELO", "GRUPO", "COLECAO", "COR", "GRADE", "MARCA",
    "OPERACAOCOMERCIAL", "MOVIMENTOTIPO", "CFOP", "PRODUTOLOCAL",
    "LOCALDEPOSITO", "BALANCO", "BALANCOPRODUTO", "ESTOQUETERCEIROS",
    "SALDOCODIGOBARRAS", "PRODUTOFILIAL", "PCPORDEMPRODUCAO",
    "FICHAPRODUCAO", "MOVIMENTOPRODUCAO", "MOVIMENTOPRODUCAOITENS",
    "SITUACAOOP", "SITUACAOAUXOP", "FERIADO",
)


def sqlite_type(firebird_definition: str) -> str:
    value = firebird_definition.upper()
    if "BLOB" in value:
        return "BLOB"
    if any(token in value for token in ("CHAR", "VARCHAR", "DATE", "TIME")):
        return "TEXT"
    if any(token in value for token in ("NUMERIC", "DECIMAL", "DOUBLE", "FLOAT")):
        return "REAL"
    if any(token in value for token in ("SMALLINT", "INTEGER", "BIGINT")):
        return "INTEGER"
    return "TEXT"


def read_metadata() -> dict[str, list[tuple[str, str]]]:
    fields: dict[str, list[tuple[str, str]]] = defaultdict(list)
    with (META_DIR / "tabelas_campos_ddl.csv").open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            if row["table"] in RAW_TABLES:
                fields[row["table"]].append((row["field"], sqlite_type(row["definition"])))
    missing = sorted(set(RAW_TABLES) - set(fields))
    if missing:
        raise RuntimeError(f"Metadados ausentes para: {', '.join(missing)}")
    return fields


def create_raw_tables(conn: sqlite3.Connection, metadata: dict[str, list[tuple[str, str]]]) -> None:
    for table in RAW_TABLES:
        columns = ",\n    ".join(f'"{name}" {kind}' for name, kind in metadata[table])
        conn.execute(f'CREATE TABLE IF NOT EXISTS "raw_{table.lower()}" (\n    {columns}\n)')


def normalize_value(value: str) -> object:
    return None if value == "" else value


def load_csv_table(conn: sqlite3.Connection, table: str, expected: list[tuple[str, str]]) -> int:
    path = CSV_DIR / f"{table}.csv"
    if not path.exists():
        print(f"[aviso] Sem arquivo de dados: {path.name}")
        return 0

    raw_name = f"raw_{table.lower()}"
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader)
        expected_names = [name for name, _ in expected]
        unknown = [name for name in header if name not in expected_names]
        if unknown:
            raise RuntimeError(
                f"Cabeçalho incompatível em {path.name}; colunas sem metadata: {unknown}"
            )
        placeholders = ",".join("?" for _ in header)
        quoted_columns = ",".join(f'"{name}"' for name in header)
        sql = f'INSERT INTO "{raw_name}" ({quoted_columns}) VALUES ({placeholders})'
        batch: list[list[object]] = []
        total = 0
        for row in reader:
            batch.append([normalize_value(value) for value in row])
            if len(batch) >= 5_000:
                conn.executemany(sql, batch)
                total += len(batch)
                batch.clear()
        if batch:
            conn.executemany(sql, batch)
            total += len(batch)
    return total


def create_raw_indexes(conn: sqlite3.Connection) -> None:
    statements = (
        "CREATE INDEX IF NOT EXISTS idx_raw_mov_cod ON raw_movimento(MOV_COD)",
        "CREATE INDEX IF NOT EXISTS idx_raw_mov_data ON raw_movimento(MOV_DTE, MOV_DTF)",
        "CREATE INDEX IF NOT EXISTS idx_raw_mov_opc ON raw_movimento(MOV_EMP, MOV_FIL, MOV_OPC)",
        "CREATE INDEX IF NOT EXISTS idx_raw_moi_mov ON raw_movimentoitens(MOI_MOV)",
        "CREATE INDEX IF NOT EXISTS idx_raw_moi_produto ON raw_movimentoitens(MOI_EMP, MOI_PRO)",
        "CREATE INDEX IF NOT EXISTS idx_raw_nfs_cod ON raw_notafiscal(NFS_COD)",
        "CREATE INDEX IF NOT EXISTS idx_raw_nfi_nfs ON raw_notafiscalitens(NFI_NFS)",
        "CREATE INDEX IF NOT EXISTS idx_raw_nfi_moi ON raw_notafiscalitens(NFI_MOI)",
        "CREATE INDEX IF NOT EXISTS idx_raw_produto_pk ON raw_produto(PRO_EMP, PRO_COD)",
        "CREATE INDEX IF NOT EXISTS idx_raw_cba_produto ON raw_codigobarras(CBA_EMP, CBA_PRO, CBA_TAM)",
        "CREATE INDEX IF NOT EXISTS idx_raw_prl_produto ON raw_produtolocal(PRL_EMP, PRL_PRO, PRL_FIL, PRL_LCD)",
        "CREATE INDEX IF NOT EXISTS idx_raw_pop_produto ON raw_pcpordemproducao(POP_EMP, POP_PRO)",
    )
    for statement in statements:
        conn.execute(statement)


def parse_date(value: object) -> date | None:
    if value is None:
        return None
    text = str(value).strip()[:10]
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        return None


def populate_dim_tempo(conn: sqlite3.Connection) -> None:
    row = conn.execute(
        """
        SELECT MIN(d), MAX(d)
        FROM (
            SELECT substr(MOV_DTE, 1, 10) AS d FROM raw_movimento WHERE MOV_DTE IS NOT NULL
            UNION ALL
            SELECT substr(MOI_DTE, 1, 10) AS d FROM raw_movimentoitens WHERE MOI_DTE IS NOT NULL
        )
        """
    ).fetchone()
    start, end = parse_date(row[0]), parse_date(row[1])
    if not start or not end:
        return
    month_names = ("", "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
                   "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro")
    weekday_names = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")
    rows = []
    current = start
    while current <= end:
        iso_year, iso_week, iso_weekday = current.isocalendar()
        week_end = current + timedelta(days=7 - iso_weekday)
        next_month = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
        month_end = next_month - timedelta(days=1)
        rows.append((
            int(current.strftime("%Y%m%d")), current.isoformat(), current.year,
            ((current.month - 1) // 3) + 1, current.month, month_names[current.month],
            iso_week, f"{iso_year:04d}-{iso_week:02d}", current.day, iso_weekday,
            weekday_names[iso_weekday - 1], week_end.isoformat(), month_end.isoformat(), 0,
        ))
        current += timedelta(days=1)
    conn.executemany(
        """INSERT OR IGNORE INTO dim_tempo
        (tempo_sk,data,ano,trimestre,mes,nome_mes,semana_iso,ano_semana_iso,dia_mes,
         dia_semana,nome_dia_semana,fim_semana,fim_mes,feriado)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", rows,
    )


def apply_factory_operation_rules(conn: sqlite3.Connection) -> None:
    """Classifica a filial 1 como fabrica, nunca como ponto de venda."""
    today = date.today().isoformat()
    conn.execute(
        """
        UPDATE cfg_operacao_demanda
        SET sinal_demanda = 0,
            validado_por = 'regra_negocio_usuario',
            data_validacao = ?,
            observacao = CASE
                WHEN operacao_codigo = 11 THEN
                    'Filial 1 e fabrica; VENDA representa envio para filiais, nao demanda final.'
                ELSE 'Filial 1 e fabrica e nao representa ponto de venda.'
            END
        WHERE empresa_codigo = 1 AND filial_codigo = 1
        """,
        (today,),
    )
    conn.executemany(
        """
        UPDATE cfg_operacao_demanda
        SET classificacao = ?, afeta_estoque = ?, sinal_estoque = ?, sinal_demanda = 0,
            validado_por = 'regra_negocio_usuario', data_validacao = ?
        WHERE empresa_codigo = 1 AND filial_codigo = 1 AND operacao_codigo = ?
        """,
        [(*rule, today, operation_code) for operation_code, rule in FACTORY_OPERATION_RULES.items()],
    )


def apply_store_operation_rules(conn: sqlite3.Connection) -> None:
    """Aplica as operacoes de varejo compartilhadas pelas filiais 2 a 6."""
    today = date.today().isoformat()
    for branch in RETAIL_BRANCHES:
        conn.executemany(
            """
            UPDATE cfg_operacao_demanda
            SET classificacao = ?, afeta_estoque = ?, sinal_estoque = ?, sinal_demanda = ?,
                validado_por = 'padrao_operacoes_lojas_2_a_6', data_validacao = ?,
                observacao = 'Mesmo codigo e nome de operacao nas filiais de varejo 2 a 6.'
            WHERE empresa_codigo = 1 AND filial_codigo = ? AND operacao_codigo = ?
            """,
            [
                (*rule, today, branch, operation_code)
                for operation_code, rule in STORE_OPERATION_RULES.items()
            ],
        )


def apply_store2_operation_rules(conn: sqlite3.Connection) -> None:
    """Compatibilidade: aplica agora as regras a todas as lojas de varejo."""
    apply_store_operation_rules(conn)


def populate_dimensions(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        INSERT OR IGNORE INTO dim_filial
        (empresa_codigo, filial_codigo, filial_nome, filial_razao, filial_tipo, filial_situacao)
        SELECT FIL_EMP, FIL_COD, NULLIF(trim(FIL_APE), ''), NULLIF(trim(FIL_RAZ), ''), FIL_TIP, FIL_SIT
        FROM raw_filial
        """
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO cfg_operacao_demanda
        (empresa_codigo, filial_codigo, operacao_codigo, operacao_nome, tipo_movimento, cfop_codigo)
        SELECT OPC_EMP, OPC_FIL, OPC_COD, NULLIF(trim(OPC_NOM), ''), OPC_MOT,
               COALESCE(OPC_CFO, OPC_CFF, OPC_CFX)
        FROM raw_operacaocomercial
        """
    )
    apply_factory_operation_rules(conn)
    apply_store_operation_rules(conn)
    conn.execute(
        """
        INSERT INTO dim_operacao
        (empresa_codigo, filial_codigo, operacao_codigo, operacao_nome, tipo_movimento, cfop_codigo,
         classificacao, afeta_estoque, sinal_estoque, sinal_demanda)
        SELECT empresa_codigo, filial_codigo, operacao_codigo, operacao_nome, tipo_movimento, cfop_codigo,
               classificacao, afeta_estoque, sinal_estoque, sinal_demanda
        FROM cfg_operacao_demanda
        WHERE 1 = 1
        ON CONFLICT (empresa_codigo, filial_codigo, operacao_codigo) DO UPDATE SET
            operacao_nome = excluded.operacao_nome,
            tipo_movimento = excluded.tipo_movimento,
            cfop_codigo = excluded.cfop_codigo,
            classificacao = excluded.classificacao,
            afeta_estoque = excluded.afeta_estoque,
            sinal_estoque = excluded.sinal_estoque,
            sinal_demanda = excluded.sinal_demanda
        """
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO dim_produto
        (empresa_codigo, produto_codigo, produto_nome, produto_apelido, modelo_codigo, modelo_nome,
         grupo_codigo, grupo_nome, colecao_codigo, colecao_nome, cor_codigo, cor_nome,
         grade_codigo, grade_nome, marca_codigo, data_cadastro, produto_situacao, vigencia_inicio)
        SELECT p.PRO_EMP, p.PRO_COD, NULLIF(trim(p.PRO_NOM), ''), NULLIF(trim(p.PRO_APE), ''),
               p.PRO_MDL, NULLIF(trim(m.MDL_NOM), ''), p.PRO_GRU, NULLIF(trim(gr.GRU_NOM), ''),
               p.PRO_CLO, NULLIF(trim(cl.CLO_NOM), ''), p.PRO_COR, NULLIF(trim(c.COR_NOM), ''),
               p.PRO_GRD, NULLIF(trim(g.GRD_NOM), ''), p.PRO_MAR, substr(p.PRO_DTC, 1, 10),
               p.PRO_SIT, COALESCE(substr(p.PRO_DTC, 1, 10), '1900-01-01')
        FROM raw_produto p
        LEFT JOIN raw_modelo m ON m.MDL_EMP = p.PRO_EMP AND m.MDL_COD = p.PRO_MDL
        LEFT JOIN raw_grupo gr ON gr.GRU_COD = p.PRO_GRU
        LEFT JOIN raw_colecao cl ON cl.CLO_COD = p.PRO_CLO
        LEFT JOIN raw_cor c ON c.COR_COD = p.PRO_COR
        LEFT JOIN raw_grade g ON g.GRD_COD = p.PRO_GRD
        """
    )
    conn.execute(
        """
        INSERT OR IGNORE INTO dim_variante
        (produto_sk, empresa_codigo, produto_codigo, tamanho_posicao, tamanho_nome,
         codigo_barras, ean, variante_situacao)
        SELECT p.produto_sk, c.CBA_EMP, c.CBA_PRO, CAST(c.CBA_TAM AS INTEGER),
               CASE CAST(c.CBA_TAM AS INTEGER)
                   WHEN 1 THEN g.GRD_G01 WHEN 2 THEN g.GRD_G02 WHEN 3 THEN g.GRD_G03
                   WHEN 4 THEN g.GRD_G04 WHEN 5 THEN g.GRD_G05 WHEN 6 THEN g.GRD_G06
                   WHEN 7 THEN g.GRD_G07 WHEN 8 THEN g.GRD_G08 WHEN 9 THEN g.GRD_G09
                   WHEN 10 THEN g.GRD_G10 WHEN 11 THEN g.GRD_G11 WHEN 12 THEN g.GRD_G12
                   WHEN 13 THEN g.GRD_G13 WHEN 14 THEN g.GRD_G14
               END,
               MIN(c.CBA_COD), MIN(c.CBA_EAN), MAX(c.CBA_SIT)
        FROM raw_codigobarras c
        JOIN dim_produto p
          ON p.empresa_codigo = c.CBA_EMP AND p.produto_codigo = c.CBA_PRO AND p.registro_atual = 1
        LEFT JOIN raw_produto rp ON rp.PRO_EMP = c.CBA_EMP AND rp.PRO_COD = c.CBA_PRO
        LEFT JOIN raw_grade g ON g.GRD_COD = rp.PRO_GRD
        WHERE CAST(c.CBA_TAM AS INTEGER) BETWEEN 1 AND 14
        GROUP BY p.produto_sk, c.CBA_EMP, c.CBA_PRO, CAST(c.CBA_TAM AS INTEGER)
        """
    )
    populate_dim_tempo(conn)


def create_views(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        DROP VIEW IF EXISTS vw_movimento_item_tamanho;
        DROP VIEW IF EXISTS vw_venda_classificada;
        DROP VIEW IF EXISTS vw_venda_efetiva;
        DROP VIEW IF EXISTS vw_demanda_empresa_periodo;
        DROP VIEW IF EXISTS vw_estoque_empresa_periodo;
        DROP VIEW IF EXISTS vw_ml_base;
        DROP VIEW IF EXISTS vw_ml_treino_h1;
        DROP VIEW IF EXISTS vw_ml_predicao;
        DROP VIEW IF EXISTS vw_ml_auditoria;
        """
    )
    branches = []
    for pos in range(1, 15):
        branches.append(
            f"""SELECT mi.MOI_COD AS movimento_item_codigo, mi.MOI_MOV AS movimento_codigo,
                       mi.MOI_EMP AS empresa_codigo, mi.MOI_FIL AS filial_codigo,
                       mi.MOI_PRO AS produto_codigo, mi.MOI_DTE AS data_item,
                       mi.MOI_GRD AS grade_codigo, {pos} AS tamanho_posicao,
                       g.GRD_G{pos:02d} AS tamanho_nome, CAST(mi.MOI_Q{pos:02d} AS REAL) AS quantidade,
                       CAST(mi.MOI_PRU AS REAL) AS preco_unitario, CAST(mi.MOI_PRC AS REAL) AS preco_cadastro,
                       mi.MOI_SIT AS status_item, mi.MOI_TIP AS tipo_item, mi.MOI_COR AS cor_codigo
                FROM raw_movimentoitens mi
                LEFT JOIN raw_grade g ON g.GRD_COD = mi.MOI_GRD
                WHERE COALESCE(CAST(mi.MOI_Q{pos:02d} AS REAL), 0) <> 0"""
        )
    branches.append(
        """SELECT mi.MOI_COD, mi.MOI_MOV, mi.MOI_EMP, mi.MOI_FIL, mi.MOI_PRO, mi.MOI_DTE,
                  mi.MOI_GRD, CAST(mi.MOI_TAM AS INTEGER),
                  CASE CAST(mi.MOI_TAM AS INTEGER)
                      WHEN 1 THEN g.GRD_G01 WHEN 2 THEN g.GRD_G02 WHEN 3 THEN g.GRD_G03
                      WHEN 4 THEN g.GRD_G04 WHEN 5 THEN g.GRD_G05 WHEN 6 THEN g.GRD_G06
                      WHEN 7 THEN g.GRD_G07 WHEN 8 THEN g.GRD_G08 WHEN 9 THEN g.GRD_G09
                      WHEN 10 THEN g.GRD_G10 WHEN 11 THEN g.GRD_G11 WHEN 12 THEN g.GRD_G12
                      WHEN 13 THEN g.GRD_G13 WHEN 14 THEN g.GRD_G14 END,
                  CAST(mi.MOI_QTD AS REAL), CAST(mi.MOI_PRU AS REAL), CAST(mi.MOI_PRC AS REAL),
                  mi.MOI_SIT, mi.MOI_TIP, mi.MOI_COR
           FROM raw_movimentoitens mi
           LEFT JOIN raw_grade g ON g.GRD_COD = mi.MOI_GRD
           WHERE COALESCE(CAST(mi.MOI_Q01 AS REAL),0) + COALESCE(CAST(mi.MOI_Q02 AS REAL),0) +
                 COALESCE(CAST(mi.MOI_Q03 AS REAL),0) + COALESCE(CAST(mi.MOI_Q04 AS REAL),0) +
                 COALESCE(CAST(mi.MOI_Q05 AS REAL),0) + COALESCE(CAST(mi.MOI_Q06 AS REAL),0) +
                 COALESCE(CAST(mi.MOI_Q07 AS REAL),0) + COALESCE(CAST(mi.MOI_Q08 AS REAL),0) +
                 COALESCE(CAST(mi.MOI_Q09 AS REAL),0) + COALESCE(CAST(mi.MOI_Q10 AS REAL),0) +
                 COALESCE(CAST(mi.MOI_Q11 AS REAL),0) + COALESCE(CAST(mi.MOI_Q12 AS REAL),0) +
                 COALESCE(CAST(mi.MOI_Q13 AS REAL),0) + COALESCE(CAST(mi.MOI_Q14 AS REAL),0) = 0
             AND COALESCE(CAST(mi.MOI_QTD AS REAL),0) <> 0
             AND CAST(mi.MOI_TAM AS INTEGER) BETWEEN 1 AND 14"""
    )
    conn.execute("CREATE VIEW vw_movimento_item_tamanho AS " + " UNION ALL ".join(branches))
    conn.executescript(
        """
        CREATE VIEW vw_venda_classificada AS
        SELECT it.*, m.MOV_DTE AS data_movimento, m.MOV_DTF AS data_fechamento,
               m.MOV_SIT AS status_movimento, m.MOV_OPC AS operacao_codigo,
               o.operacao_sk, o.classificacao, o.afeta_estoque,
               o.sinal_estoque, o.sinal_demanda,
               v.variante_sk, p.produto_sk, f.filial_sk,
               nfi.NFI_COD AS nota_fiscal_item_codigo, nfi.NFI_NFS AS nota_fiscal_codigo,
               nfi.NFI_SIT AS status_fiscal_item
        FROM vw_movimento_item_tamanho it
        JOIN raw_movimento m ON m.MOV_COD = it.movimento_codigo
        LEFT JOIN dim_operacao o
          ON o.empresa_codigo = m.MOV_EMP AND o.filial_codigo = m.MOV_FIL
         AND o.operacao_codigo = m.MOV_OPC
        LEFT JOIN dim_produto p
          ON p.empresa_codigo = it.empresa_codigo AND p.produto_codigo = it.produto_codigo
         AND p.registro_atual = 1
        LEFT JOIN dim_variante v
          ON v.empresa_codigo = it.empresa_codigo AND v.produto_codigo = it.produto_codigo
         AND v.tamanho_posicao = it.tamanho_posicao
        LEFT JOIN dim_filial f
          ON f.empresa_codigo = it.empresa_codigo AND f.filial_codigo = it.filial_codigo
        LEFT JOIN raw_notafiscalitens nfi ON nfi.NFI_MOI = it.movimento_item_codigo;

        CREATE VIEW vw_venda_efetiva AS
        SELECT * FROM vw_venda_classificada
        WHERE classificacao = 'VENDA' AND sinal_demanda = 1
          AND COALESCE(status_movimento, '') <> 'C';

        CREATE VIEW vw_demanda_empresa_periodo AS
        SELECT periodo, variante_sk, produto_sk,
               SUM(quantidade_vendida) AS quantidade_vendida,
               SUM(quantidade_devolvida) AS quantidade_devolvida,
               SUM(demanda_liquida) AS demanda_liquida,
               SUM(receita) AS receita,
               CASE WHEN SUM(quantidade_vendida) = 0 THEN NULL
                    ELSE SUM(receita) / SUM(quantidade_vendida) END AS preco_medio
        FROM fato_demanda_periodo
        GROUP BY periodo, variante_sk, produto_sk;

        CREATE VIEW vw_estoque_empresa_periodo AS
        SELECT periodo, variante_sk,
               SUM(estoque_inicial) AS estoque_inicial,
               SUM(entradas) AS entradas, SUM(saidas) AS saidas,
               SUM(estoque_final) AS estoque_final,
               SUM(quantidade_reservada) AS quantidade_reservada,
               MAX(dias_sem_estoque) AS dias_sem_estoque,
               MAX(teve_ruptura) AS teve_ruptura
        FROM fato_estoque_snapshot
        GROUP BY periodo, variante_sk;

        CREATE VIEW vw_ml_base AS
        SELECT d.periodo, d.variante_sk, d.produto_sk, d.filial_sk,
               p.modelo_codigo, p.grupo_codigo, p.colecao_codigo, p.cor_codigo,
               v.tamanho_posicao, d.quantidade_vendida, d.quantidade_devolvida,
               d.demanda_liquida, d.receita, d.preco_medio,
               d.estoque_inicial, d.estoque_final, d.dias_sem_estoque,
               d.teve_ruptura, d.idade_produto_periodos
        FROM fato_demanda_periodo d
        JOIN dim_produto p ON p.produto_sk = d.produto_sk
        JOIN dim_variante v ON v.variante_sk = d.variante_sk;

        CREATE VIEW vw_ml_treino_h1 AS
        WITH f AS (
            SELECT b.*,
                   LAG(demanda_liquida, 1) OVER w AS venda_lag_1,
                   LAG(demanda_liquida, 2) OVER w AS venda_lag_2,
                   LAG(demanda_liquida, 4) OVER w AS venda_lag_4,
                   AVG(demanda_liquida) OVER (
                       PARTITION BY filial_sk, variante_sk ORDER BY periodo
                       ROWS BETWEEN 4 PRECEDING AND 1 PRECEDING
                   ) AS media_movel_4,
                   AVG(demanda_liquida) OVER (
                       PARTITION BY filial_sk, variante_sk ORDER BY periodo
                       ROWS BETWEEN 8 PRECEDING AND 1 PRECEDING
                   ) AS media_movel_8,
                   LEAD(demanda_liquida, 1) OVER w AS target_demanda_h1
            FROM vw_ml_base b
            WINDOW w AS (PARTITION BY filial_sk, variante_sk ORDER BY periodo)
        )
        SELECT * FROM f WHERE target_demanda_h1 IS NOT NULL;

        CREATE VIEW vw_ml_predicao AS
        WITH f AS (
            SELECT b.*,
                   LAG(demanda_liquida, 1) OVER w AS venda_lag_1,
                   LAG(demanda_liquida, 2) OVER w AS venda_lag_2,
                   LAG(demanda_liquida, 4) OVER w AS venda_lag_4,
                   AVG(demanda_liquida) OVER (
                       PARTITION BY filial_sk, variante_sk ORDER BY periodo
                       ROWS BETWEEN 4 PRECEDING AND 1 PRECEDING
                   ) AS media_movel_4,
                   AVG(demanda_liquida) OVER (
                       PARTITION BY filial_sk, variante_sk ORDER BY periodo
                       ROWS BETWEEN 8 PRECEDING AND 1 PRECEDING
                   ) AS media_movel_8
            FROM vw_ml_base b
            WINDOW w AS (PARTITION BY filial_sk, variante_sk ORDER BY periodo)
        )
        SELECT * FROM f WHERE periodo = (SELECT MAX(periodo) FROM f);

        CREATE VIEW vw_ml_auditoria AS
        SELECT 'operacao_nao_classificada' AS problema, COUNT(*) AS quantidade
        FROM cfg_operacao_demanda WHERE classificacao IS NULL
        UNION ALL
        SELECT 'produto_sem_dimensao', COUNT(*) FROM vw_venda_classificada WHERE produto_sk IS NULL
        UNION ALL
        SELECT 'variante_sem_dimensao', COUNT(*) FROM vw_venda_classificada WHERE variante_sk IS NULL
        UNION ALL
        SELECT 'filial_sem_dimensao', COUNT(*) FROM vw_venda_classificada WHERE filial_sk IS NULL;
        """
    )


def populate_missing_variants_from_movements(conn: sqlite3.Connection) -> int:
    """Preserva variantes historicas ausentes no cadastro atual de barras."""
    before = conn.total_changes
    conn.execute(
        """
        INSERT OR IGNORE INTO dim_variante
        (produto_sk, empresa_codigo, produto_codigo, tamanho_posicao,
         tamanho_nome, codigo_barras, ean, variante_situacao)
        SELECT p.produto_sk, it.empresa_codigo, it.produto_codigo,
               it.tamanho_posicao, MAX(NULLIF(trim(it.tamanho_nome), '')),
               NULL, NULL, 'HISTORICO_SEM_CADASTRO_ATUAL'
        FROM vw_movimento_item_tamanho it
        JOIN dim_produto p
          ON p.empresa_codigo = it.empresa_codigo
         AND p.produto_codigo = it.produto_codigo
         AND p.registro_atual = 1
        WHERE it.tamanho_posicao BETWEEN 1 AND 14
        GROUP BY p.produto_sk, it.empresa_codigo, it.produto_codigo,
                 it.tamanho_posicao
        """
    )
    return conn.total_changes - before


def build(db_path: Path, load_data: bool, replace: bool) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if replace and db_path.exists():
        db_path.unlink()
    metadata = read_metadata()
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        create_raw_tables(conn, metadata)
        if load_data:
            for table in RAW_TABLES:
                raw_name = f"raw_{table.lower()}"
                if conn.execute(f'SELECT COUNT(*) FROM "{raw_name}"').fetchone()[0]:
                    continue
                total = load_csv_table(conn, table, metadata[table])
                print(f"[carga] {table}: {total:,} registros")
                conn.commit()
        create_raw_indexes(conn)
        conn.executescript(ANALYTICS_SCHEMA.read_text(encoding="utf-8"))
        populate_dimensions(conn)
        create_views(conn)
        historical_variants = populate_missing_variants_from_movements(conn)
        print(f"[carga] Variantes historicas recuperadas: {historical_variants:,}")
        conn.execute("PRAGMA optimize")
        conn.commit()
    print(f"[ok] Banco criado em: {db_path}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--schema-only", action="store_true", help="Cria as tabelas sem carregar os CSVs atuais")
    parser.add_argument("--replace", action="store_true", help="Substitui o banco existente")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    build(args.db.resolve(), load_data=not args.schema_only, replace=args.replace)
