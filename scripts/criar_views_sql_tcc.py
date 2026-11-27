#!/usr/bin/env python3
"""Criacao das Views SQL no banco relacional tcc_demanda_25_10.db.

Implementa a camada semantica analitica solicitada pelo orientador,
permitindo consultar vendas comerciais saneadas, agregacoes hierarquicas
e o dataset analitico completo diretamente via SQL no SQLite.
"""

import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "tcc_demanda_25_10.db"


def criar_views():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    print(f"Conectando ao banco {DB_PATH.name}...")

    # 1. View de Vendas Comerciais Saneadas (Transacional granular)
    c.execute("DROP VIEW IF EXISTS vw_vendas_comerciais_saneadas")
    c.execute("""
    CREATE VIEW vw_vendas_comerciais_saneadas AS
    SELECT 
        i.MOI_EMP as empresa_cod,
        i.MOI_FIL as filial_cod,
        i.MOI_MOV as movimento_cod,
        p.PRO_COD as produto_cod,
        COALESCE(UPPER(TRIM(m.MDL_NOM)), UPPER(TRIM(p.PRO_NOM))) as modelo_nome,
        COALESCE(c.CLO_NOM, 'SEM_COLECAO') as colecao_nome,
        CASE 
            WHEN c.CLO_NOM LIKE '%26/27%' OR c.CLO_NOM LIKE '%26-27%' THEN 2027.0
            WHEN c.CLO_NOM LIKE '%25/26%' OR c.CLO_NOM LIKE '%25-26%' THEN 2026.0
            WHEN c.CLO_NOM LIKE '%24/25%' OR c.CLO_NOM LIKE '%24-25%' THEN 2025.0
            WHEN c.CLO_NOM LIKE '%23/24%' OR c.CLO_NOM LIKE '%23-24%' THEN 2024.0
            WHEN c.CLO_NOM LIKE '%22/23%' OR c.CLO_NOM LIKE '%22-23%' THEN 2023.0
            WHEN c.CLO_NOM LIKE '%2026%' THEN 2026.0
            WHEN c.CLO_NOM LIKE '%2025%' THEN 2025.0
            WHEN c.CLO_NOM LIKE '%2024%' THEN 2024.0
            ELSE 2025.0
        END as ano_colecao,
        CASE 
            WHEN UPPER(c.CLO_NOM) LIKE '%FITNESS%' THEN 'FITNESS'
            WHEN UPPER(c.CLO_NOM) LIKE '%VERA%' OR UPPER(c.CLO_NOM) LIKE '%PRAIA%' THEN 'VERAO'
            ELSE 'OUTROS'
        END as linha,
        SUBSTR(mov.MOV_DTE, 1, 10) as data_venda,
        date(SUBSTR(mov.MOV_DTE, 1, 10), 'weekday 0') as periodo_semanal,
        CASE WHEN (ABS(COALESCE(i.MOI_Q01,0))+ABS(COALESCE(i.MOI_Q02,0))+ABS(COALESCE(i.MOI_Q03,0))+ABS(COALESCE(i.MOI_Q04,0))+ABS(COALESCE(i.MOI_Q05,0))+ABS(COALESCE(i.MOI_Q06,0))+ABS(COALESCE(i.MOI_Q07,0))+ABS(COALESCE(i.MOI_Q08,0))+ABS(COALESCE(i.MOI_Q09,0))+ABS(COALESCE(i.MOI_Q10,0))+ABS(COALESCE(i.MOI_Q11,0))+ABS(COALESCE(i.MOI_Q12,0))+ABS(COALESCE(i.MOI_Q13,0))+ABS(COALESCE(i.MOI_Q14,0))) > 0
             THEN (ABS(COALESCE(i.MOI_Q01,0))+ABS(COALESCE(i.MOI_Q02,0))+ABS(COALESCE(i.MOI_Q03,0))+ABS(COALESCE(i.MOI_Q04,0))+ABS(COALESCE(i.MOI_Q05,0))+ABS(COALESCE(i.MOI_Q06,0))+ABS(COALESCE(i.MOI_Q07,0))+ABS(COALESCE(i.MOI_Q08,0))+ABS(COALESCE(i.MOI_Q09,0))+ABS(COALESCE(i.MOI_Q10,0))+ABS(COALESCE(i.MOI_Q11,0))+ABS(COALESCE(i.MOI_Q12,0))+ABS(COALESCE(i.MOI_Q13,0))+ABS(COALESCE(i.MOI_Q14,0)))
             ELSE ABS(COALESCE(i.MOI_QTD,0)) 
        END as quantidade
    FROM raw_movimentoitens i
    JOIN raw_movimento mov ON mov.MOV_EMP = i.MOI_EMP AND mov.MOV_FIL = i.MOI_FIL AND mov.MOV_COD = i.MOI_MOV
    JOIN raw_produto p ON p.PRO_EMP = i.MOI_EMP AND p.PRO_COD = i.MOI_PRO
    LEFT JOIN raw_modelo m ON m.MDL_EMP = p.PRO_EMP AND m.MDL_COD = p.PRO_MDL
    LEFT JOIN raw_colecao c ON c.CLO_COD = p.PRO_CLO
    WHERE i.MOI_FIL BETWEEN 2 AND 6
      AND mov.MOV_OPC IN (5, 12)
      AND (mov.MOV_SIT IS NULL OR mov.MOV_SIT != 'C')
      AND (i.MOI_GRD IS NOT NULL AND TRIM(CAST(i.MOI_GRD AS TEXT)) != '')
    """)

    # 2. View de Demanda Semanal por Colecao
    c.execute("DROP VIEW IF EXISTS vw_demanda_semanal_colecao")
    c.execute("""
    CREATE VIEW vw_demanda_semanal_colecao AS
    SELECT 
        periodo_semanal as periodo,
        colecao_nome as colecao,
        linha,
        ano_colecao,
        SUM(quantidade) as vendas,
        COUNT(DISTINCT produto_cod) as produtos_ativos
    FROM vw_vendas_comerciais_saneadas
    WHERE linha IN ('VERAO', 'FITNESS')
    GROUP BY periodo_semanal, colecao_nome, linha, ano_colecao
    """)

    # 3. View de Demanda Semanal por Linha Macro
    c.execute("DROP VIEW IF EXISTS vw_demanda_semanal_linha")
    c.execute("""
    CREATE VIEW vw_demanda_semanal_linha AS
    SELECT 
        periodo_semanal as periodo,
        linha,
        SUM(quantidade) as vendas,
        COUNT(DISTINCT colecao_nome) as colecoes_ativas,
        COUNT(DISTINCT produto_cod) as produtos_ativos
    FROM vw_vendas_comerciais_saneadas
    WHERE linha IN ('VERAO', 'FITNESS')
    GROUP BY periodo_semanal, linha
    """)

    # 4. View de Demanda Semanal por Modelo Granular
    c.execute("DROP VIEW IF EXISTS vw_demanda_semanal_modelo")
    c.execute("""
    CREATE VIEW vw_demanda_semanal_modelo AS
    SELECT 
        periodo_semanal as periodo,
        modelo_nome,
        colecao_nome as colecao,
        linha,
        SUM(quantidade) as vendas
    FROM vw_vendas_comerciais_saneadas
    WHERE linha IN ('VERAO', 'FITNESS')
    GROUP BY periodo_semanal, modelo_nome, colecao_nome, linha
    """)

    # 5. View de Clima Semanal (INMET)
    c.execute("DROP VIEW IF EXISTS vw_clima_semanal")
    c.execute("""
    CREATE VIEW vw_clima_semanal AS
    SELECT 
        date(data, 'weekday 0') as periodo,
        AVG(temp_max) as temp_max_sem,
        AVG(temp_media) as temp_med_sem,
        SUM(chuva_total_mm) as chuva_sem
    FROM ext_inmet_clima_diario
    GROUP BY date(data, 'weekday 0')
    """)

    # 6. View de Indicador Economico Mensal do Varejo (IBGE/PMC)
    c.execute("DROP VIEW IF EXISTS vw_ibge_pmc_mensal")
    c.execute("""
    CREATE VIEW vw_ibge_pmc_mensal AS
    SELECT 
        ano_mes,
        valor as ibge_pmc_vol
    FROM ext_ibge_pmc
    WHERE indicador = 'PMC - Número-índice (2022=100)'
      AND variavel = 'Volume de vendas'
      AND territorio_nome = 'Espírito Santo'
    """)

    # 7. View do Dataset Analitico Completo de Colecao (Fusao Interno + Externo)
    c.execute("DROP VIEW IF EXISTS vw_dataset_analitico_colecao")
    c.execute("""
    CREATE VIEW vw_dataset_analitico_colecao AS
    SELECT 
        d.periodo,
        d.colecao,
        d.linha,
        d.ano_colecao,
        d.vendas,
        d.produtos_ativos,
        ROUND(c.temp_max_sem, 2) as temp_max_sem,
        ROUND(c.temp_med_sem, 2) as temp_med_sem,
        ROUND(c.chuva_sem, 2) as chuva_sem,
        ROUND(p.ibge_pmc_vol, 2) as ibge_pmc_vol
    FROM vw_demanda_semanal_colecao d
    LEFT JOIN vw_clima_semanal c ON c.periodo = d.periodo
    LEFT JOIN vw_ibge_pmc_mensal p ON p.ano_mes = strftime('%Y-%m', date(d.periodo, '-1 month'))
    """)

    conn.commit()

    views = c.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall()
    print("\nViews SQL criadas com sucesso no banco relacional:")
    for v in views:
        qtd = c.execute(f"SELECT COUNT(*) FROM {v[0]}").fetchone()[0]
        print(f" - {v[0]:32s} ({qtd:>8,d} registros retornados)")

    conn.close()


if __name__ == "__main__":
    criar_views()
