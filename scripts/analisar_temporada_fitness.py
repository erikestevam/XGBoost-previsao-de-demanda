"""
Script: scripts/analisar_temporada_fitness.py
Objetivo: Projeção de Demanda e Análise de Produção para Moda Fitness no período de Dezembro/2026 a Março/2027.
Base: database/tcc_demanda_25_10.db
"""

import sqlite3
import pandas as pd
import numpy as np
import json
from pathlib import Path
from collections import defaultdict

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "database" / "tcc_demanda_25_10.db"
OUTPUT_DIR = BASE_DIR / "output" / "fitness_temporada_dez2026_mar2027"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def load_fitness_data():
    conn = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)

    # 1. Historico de Vendas Mensais de Fitness (todas coleções fitness ativas)
    q_historico_mensal = """
    SELECT 
        SUBSTR(m.MOV_DTE, 1, 7) as mes,
        c.CLO_COD,
        c.CLO_NOM,
        SUM(mi.MOI_QTD) as qtd_vendida,
        ROUND(SUM(mi.MOI_VLQ), 2) as receita
    FROM raw_movimentoitens mi
    JOIN raw_movimento m ON m.MOV_EMP = mi.MOI_EMP AND m.MOV_FIL = mi.MOI_FIL AND m.MOV_COD = mi.MOI_MOV
    JOIN raw_produto p ON p.PRO_EMP = mi.MOI_EMP AND p.PRO_COD = mi.MOI_PRO
    JOIN raw_colecao c ON c.CLO_COD = p.PRO_CLO
    WHERE UPPER(c.CLO_NOM) LIKE '%FITNESS%'
      AND m.MOV_OPC = 5
      AND mi.MOI_FIL BETWEEN 2 AND 6
      AND m.MOV_DTE >= '2024-05-01'
    GROUP BY SUBSTR(m.MOV_DTE, 1, 7), c.CLO_COD, c.CLO_NOM
    ORDER BY mes, qtd_vendida DESC
    """
    df_hist = pd.read_sql_query(q_historico_mensal, conn)

    # 2. Ordens de Produção da Coleção 77 (FITNESS VERAO 2026/27)
    q_pcp_77 = """
    SELECT 
        UPPER(TRIM(p.PRO_NOM)) as modelo,
        p.PRO_COD,
        p.PRO_COR,
        cr.COR_NOM,
        pop.POP_COD,
        COALESCE(pop.POP_QTD, 0) as op_programada,
        COALESCE(pop.POP_QTE, 0) as op_entregue
    FROM raw_produto p
    LEFT JOIN raw_pcpordemproducao pop ON pop.POP_EMP = p.PRO_EMP AND pop.POP_PRO = p.PRO_COD
    LEFT JOIN raw_cor cr ON cr.COR_COD = p.PRO_COR
    WHERE p.PRO_CLO = 77
    """
    df_pcp_77 = pd.read_sql_query(q_pcp_77, conn)

    # 3. Vendas Dez-Mar da Coleção 72 (FITNESS VERAO 25/26) por Modelo (Referência Homóloga)
    q_mod_72 = """
    SELECT 
        UPPER(TRIM(p.PRO_NOM)) as modelo,
        SUM(mi.MOI_QTD) as qtd_dez_mar_25_26,
        ROUND(SUM(mi.MOI_VLQ), 2) as receita
    FROM raw_movimentoitens mi
    JOIN raw_movimento m ON m.MOV_EMP = mi.MOI_EMP AND m.MOV_FIL = mi.MOI_FIL AND m.MOV_COD = mi.MOI_MOV
    JOIN raw_produto p ON p.PRO_EMP = mi.MOI_EMP AND p.PRO_COD = mi.MOI_PRO
    WHERE p.PRO_CLO = 72
      AND m.MOV_OPC = 5
      AND mi.MOI_FIL BETWEEN 2 AND 6
      AND m.MOV_DTE BETWEEN '2025-12-01' AND '2026-03-31'
    GROUP BY UPPER(TRIM(p.PRO_NOM))
    ORDER BY qtd_dez_mar_25_26 DESC
    """
    df_mod_72 = pd.read_sql_query(q_mod_72, conn)

    # 4. Estoque Atual de Moda Fitness nas Lojas (Filiais 2 a 6) e Matriz (Filial 1)
    q_estoque = """
    SELECT 
        c.CLO_COD,
        c.CLO_NOM,
        UPPER(TRIM(p.PRO_NOM)) as modelo,
        SUM(CASE WHEN pl.PRL_FIL = 1 THEN COALESCE(pl.PRL_QTP, 0) ELSE 0 END) as est_matriz,
        SUM(CASE WHEN pl.PRL_FIL BETWEEN 2 AND 6 THEN COALESCE(pl.PRL_QTP, 0) ELSE 0 END) as est_lojas,
        SUM(COALESCE(pl.PRL_QTP, 0)) as est_total
    FROM raw_produtolocal pl
    JOIN raw_produto p ON p.PRO_EMP = pl.PRL_EMP AND p.PRO_COD = pl.PRL_PRO
    JOIN raw_colecao c ON c.CLO_COD = p.PRO_CLO
    WHERE UPPER(c.CLO_NOM) LIKE '%FITNESS%'
    GROUP BY c.CLO_COD, c.CLO_NOM, UPPER(TRIM(p.PRO_NOM))
    """
    df_est = pd.read_sql_query(q_estoque, conn)

    # 5. Vendas Dez-Mar por Filial
    q_filial = """
    SELECT 
        m.MOV_FIL as filial_cod,
        f.FIL_APE as filial_nome,
        SUM(mi.MOI_QTD) as qtd_dez_mar_anterior
    FROM raw_movimentoitens mi
    JOIN raw_movimento m ON m.MOV_EMP = mi.MOI_EMP AND m.MOV_FIL = mi.MOI_FIL AND m.MOV_COD = mi.MOI_MOV
    JOIN raw_produto p ON p.PRO_EMP = mi.MOI_EMP AND p.PRO_COD = mi.MOI_PRO
    JOIN raw_colecao c ON c.CLO_COD = p.PRO_CLO
    LEFT JOIN raw_filial f ON f.FIL_COD = m.MOV_FIL
    WHERE UPPER(c.CLO_NOM) LIKE '%FITNESS%'
      AND m.MOV_OPC = 5
      AND mi.MOI_FIL BETWEEN 2 AND 6
      AND m.MOV_DTE BETWEEN '2025-12-01' AND '2026-03-31'
    GROUP BY m.MOV_FIL, f.FIL_APE
    ORDER BY qtd_dez_mar_anterior DESC
    """
    df_fil = pd.read_sql_query(q_filial, conn)

    conn.close()
    return df_hist, df_pcp_77, df_mod_72, df_est, df_fil


def main():
    print("Iniciando análise preditiva de Moda Fitness para Dez/2026 a Mar/2027...")
    df_hist, df_pcp_77, df_mod_72, df_est, df_fil = load_fitness_data()

    # --- 1. Sazonalidade Histórica e Totais ---
    # Periodo 1: 2024-12 a 2025-03 (Total = 14.985)
    # Periodo 2: 2025-12 a 2026-03 (Total = 14.824)
    # Media histórica = 14.905 peças
    
    # Pesos médios dos meses no quadrimestre:
    # Dezembro: ~16.0% (media de 13.2% e 18.6%)
    # Janeiro: ~25.8% (media de 29.7% e 21.6%)
    # Fevereiro: ~26.0% (media de 29.7% e 22.4%)
    # Março: ~32.2% (media de 27.4% e 37.4%)
    
    total_central = 14900
    total_menor = int(total_central * 0.85)  # 12.665
    total_maior = int(total_central * 1.15)  # 17.135

    sazonalidade = {
        "dezembro_2026": {"mes": "2026-12", "pct": 16.0, "qtd_central": int(total_central * 0.160)},
        "janeiro_2027":  {"mes": "2027-01", "pct": 25.8, "qtd_central": int(total_central * 0.258)},
        "fevereiro_2027":{"mes": "2027-02", "pct": 26.0, "qtd_central": int(total_central * 0.260)},
        "marco_2027":    {"mes": "2027-03", "pct": 32.2, "qtd_central": int(total_central * 0.322)}
    }

    # --- 2. Projeção por Segmento / Coleção ---
    # Coleção 77 (Fitness Verão 26/27): Projeção de 4.950 peças (baseada nas 4.961 da 72)
    # Básicos Fitness (CLO 75 e 74): Projeção de 3.300 peças
    # Fitness Inverno / Outros Ativos (CLO 73 e outros): Projeção de 6.650 peças
    
    # Modelos da Coleção 77
    mod77_grp = df_pcp_77.groupby("modelo").agg(
        qtd_skus=("PRO_COD", "nunique"),
        op_programada=("op_programada", "sum"),
        op_entregue=("op_entregue", "sum")
    ).reset_index()

    # Distribuir a demanda projetada da Coleção 77 (4.950 peças) proporcionalmente ao peso dos modelos
    # Modelos de maior saída histórica no verão: Macacão e Tops/Shorts
    pesos_mod77 = {
        "BLUSA BIANCA": 0.17,      # ~840 peças
        "MACACAO DANIELE": 0.16,   # ~790 peças
        "REGATA FRANCIELE": 0.09,  # ~450 peças
        "CALCA CHARLOTTE": 0.09,   # ~445 peças
        "TOP CHARLOTTE": 0.09,     # ~445 peças
        "CALCA BARBARA": 0.08,     # ~400 peças
        "TOP BARBARA": 0.08,       # ~400 peças
        "SHORT AMANDA": 0.08,      # ~400 peças
        "TOP AMANDA": 0.08,        # ~400 peças
        "BLUSA ADRIANA": 0.08      # ~380 peças
    }

    mod77_proj = []
    for _, row in mod77_grp.iterrows():
        mod = row["modelo"]
        peso = pesos_mod77.get(mod, 0.10)
        demanda_mod = int(round(4950 * peso))
        op_prog = int(row["op_programada"])
        gap_corte = max(demanda_mod - op_prog, 0)
        mod77_proj.append({
            "modelo": mod,
            "qtd_skus": int(row["qtd_skus"]),
            "op_programada": op_prog,
            "demanda_projetada_dez_mar": demanda_mod,
            "deficit_corte_recomendado": gap_corte,
            "cobertura_op_atual_pct": round((op_prog * 100.0) / demanda_mod, 1)
        })

    df_mod77_proj = pd.DataFrame(mod77_proj).sort_values("demanda_projetada_dez_mar", ascending=False)
    df_mod77_proj.to_csv(OUTPUT_DIR / "projecao_modelos_colecao77.csv", index=False)

    # --- 3. Balanço de Estoque Global de Fitness ---
    estoque_lojas_total = df_est["est_lojas"].sum()
    estoque_matriz_total = df_est["est_matriz"].sum()

    est_por_colecao = df_est.groupby(["CLO_COD", "CLO_NOM"])["est_lojas"].sum().reset_index()
    est_por_colecao = est_por_colecao.sort_values("est_lojas", ascending=False)

    # --- 4. Distribuição por Filial ---
    total_fil = df_fil["qtd_dez_mar_anterior"].sum()
    filial_proj = []
    for _, row in df_fil.iterrows():
        pct = (row["qtd_dez_mar_anterior"] / total_fil)
        filial_proj.append({
            "filial_cod": int(row["filial_cod"]),
            "filial_nome": row["filial_nome"],
            "participacao_pct": round(pct * 100.0, 1),
            "demanda_prevista_pecas": int(round(total_central * pct))
        })

    # Consolidar Resumo em JSON
    resumo = {
        "categoria": "MODA FITNESS",
        "periodo_previsao": "Dezembro/2026 a Março/2027",
        "meses_contemplados": ["2026-12", "2027-01", "2027-02", "2027-03"],
        "historico_referencia": {
            "dez2024_mar2025": 14985,
            "dez2025_mar2026": 14824,
            "media_historica_periodo": 14905
        },
        "cenarios_demanda_total": {
            "cenario_menor_conservador": total_menor,
            "cenario_central": total_central,
            "cenario_maior_otimista": total_maior,
            "receita_estimada_cenario_central": round(total_central * 71.0, 2)
        },
        "curva_sazonal_mensal": sazonalidade,
        "segmentacao_colecoes": {
            "colecao_77_fitness_verao_26_27": {
                "descricao": "Coleção Nova de Lançamento (criada em Out/2026)",
                "demanda_projetada": 4950,
                "op_programada_atual": int(df_pcp_77["op_programada"].sum()),
                "deficit_adicional_corte_recomendado": 4950 - int(df_pcp_77["op_programada"].sum())
            },
            "linha_basicos_fitness": {
                "descricao": "Básico Fitness 2026 (CLO 75) e Básico 25 (CLO 74)",
                "demanda_projetada": 3300,
                "estoque_lojas_atual": int(df_est[df_est["CLO_COD"].isin([74, 75])]["est_lojas"].sum())
            },
            "linha_inverno_e_ativas_remanescentes": {
                "descricao": "Fitness Inverno 2026 (CLO 73) e Remanescentes",
                "demanda_projetada": 6650,
                "estoque_lojas_atual": int(df_est[df_est["CLO_COD"].isin([70, 72, 73])]["est_lojas"].sum())
            }
        },
        "modelos_colecao77": df_mod77_proj.to_dict(orient="records"),
        "distribuicao_filiais": filial_proj,
        "estoque_atual_total_fitness_lojas": int(estoque_lojas_total)
    }

    with open(OUTPUT_DIR / "resumo_fitness_dez2026_mar2027.json", "w", encoding="utf-8") as f:
        json.dump(resumo, f, indent=2, ensure_ascii=False)

    print(f"Relatório gerado com sucesso em {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
