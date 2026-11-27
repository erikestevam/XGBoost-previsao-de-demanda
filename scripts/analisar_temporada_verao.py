#!/usr/bin/env python3
"""Analise e projecao de demanda para a temporada de Verao (Dezembro/2026 a Marco/2027).

Compara a ultima colecao de verao completa (VERAO 25/26) com a colecao corrente (VERAO 26/27)
e estima necessidades brutas e liquidas de producao para as pecas nas filiais 2 a 6.
"""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "tcc_demanda_25_10.db"
OUTPUT_DIR = ROOT / "output" / "verao_temporada_dez2026_mar2027"


def query_sales_by_model(conn: sqlite3.Connection):
    """Retorna vendas historicas agregadas por modelo e temporada."""
    qty_expr = """
    CASE WHEN (ABS(COALESCE(mi.MOI_Q01,0))+ABS(COALESCE(mi.MOI_Q02,0))+ABS(COALESCE(mi.MOI_Q03,0))+ABS(COALESCE(mi.MOI_Q04,0))+ABS(COALESCE(mi.MOI_Q05,0))+ABS(COALESCE(mi.MOI_Q06,0))+ABS(COALESCE(mi.MOI_Q07,0))+ABS(COALESCE(mi.MOI_Q08,0))+ABS(COALESCE(mi.MOI_Q09,0))+ABS(COALESCE(mi.MOI_Q10,0))+ABS(COALESCE(mi.MOI_Q11,0))+ABS(COALESCE(mi.MOI_Q12,0))+ABS(COALESCE(mi.MOI_Q13,0))+ABS(COALESCE(mi.MOI_Q14,0))) > 0 
        THEN (ABS(COALESCE(mi.MOI_Q01,0))+ABS(COALESCE(mi.MOI_Q02,0))+ABS(COALESCE(mi.MOI_Q03,0))+ABS(COALESCE(mi.MOI_Q04,0))+ABS(COALESCE(mi.MOI_Q05,0))+ABS(COALESCE(mi.MOI_Q06,0))+ABS(COALESCE(mi.MOI_Q07,0))+ABS(COALESCE(mi.MOI_Q08,0))+ABS(COALESCE(mi.MOI_Q09,0))+ABS(COALESCE(mi.MOI_Q10,0))+ABS(COALESCE(mi.MOI_Q11,0))+ABS(COALESCE(mi.MOI_Q12,0))+ABS(COALESCE(mi.MOI_Q13,0))+ABS(COALESCE(mi.MOI_Q14,0)))
        ELSE ABS(COALESCE(mi.MOI_QTD,0)) END
    """

    sql = f"""
    SELECT 
        UPPER(TRIM(p.PRO_NOM)) as modelo_nome,
        c.CLO_COD as colecao_cod,
        c.CLO_NOM as colecao_nome,
        SUBSTR(m.MOV_DTE, 1, 7) as mes,
        SUM({qty_expr}) as quantidade
    FROM raw_produto p
    JOIN raw_colecao c ON c.CLO_COD = p.PRO_CLO
    JOIN raw_movimentoitens mi ON mi.MOI_EMP = p.PRO_EMP AND mi.MOI_PRO = p.PRO_COD AND mi.MOI_FIL BETWEEN 2 AND 6
    JOIN raw_movimento m ON m.MOV_EMP = mi.MOI_EMP AND m.MOV_FIL = mi.MOI_FIL AND m.MOV_COD = mi.MOI_MOV 
                       AND m.MOV_OPC = 5 AND (m.MOV_SIT IS NULL OR m.MOV_SIT != 'C')
    WHERE c.CLO_COD IN (69, 71, 76)
      AND mi.MOI_GRD IS NOT NULL AND TRIM(CAST(mi.MOI_GRD AS TEXT)) <> ''
    GROUP BY UPPER(TRIM(p.PRO_NOM)), c.CLO_COD, c.CLO_NOM, SUBSTR(m.MOV_DTE, 1, 7)
    ORDER BY modelo_nome, mes
    """
    cursor = conn.cursor()
    return cursor.execute(sql).fetchall()


def query_current_stock(conn: sqlite3.Connection):
    """Consulta saldo exportado de estoque (raw_produtolocal) por modelo nas filiais 1 a 6."""
    stock_qty_expr = """
    CASE WHEN (COALESCE(PRL_Q01,0)+COALESCE(PRL_Q02,0)+COALESCE(PRL_Q03,0)+COALESCE(PRL_Q04,0)+COALESCE(PRL_Q05,0)+COALESCE(PRL_Q06,0)+COALESCE(PRL_Q07,0)+COALESCE(PRL_Q08,0)+COALESCE(PRL_Q09,0)+COALESCE(PRL_Q10,0)+COALESCE(PRL_Q11,0)+COALESCE(PRL_Q12,0)+COALESCE(PRL_Q13,0)+COALESCE(PRL_Q14,0)) <> 0
        THEN (COALESCE(PRL_Q01,0)+COALESCE(PRL_Q02,0)+COALESCE(PRL_Q03,0)+COALESCE(PRL_Q04,0)+COALESCE(PRL_Q05,0)+COALESCE(PRL_Q06,0)+COALESCE(PRL_Q07,0)+COALESCE(PRL_Q08,0)+COALESCE(PRL_Q09,0)+COALESCE(PRL_Q10,0)+COALESCE(PRL_Q11,0)+COALESCE(PRL_Q12,0)+COALESCE(PRL_Q13,0)+COALESCE(PRL_Q14,0))
        ELSE COALESCE(PRL_QTP, 0) END
    """

    sql = f"""
    SELECT 
        UPPER(TRIM(p.PRO_NOM)) as modelo_nome,
        c.CLO_COD,
        SUM({stock_qty_expr}) as saldo_total,
        SUM(CASE WHEN pl.PRL_FIL = 1 THEN {stock_qty_expr} ELSE 0 END) as saldo_matriz,
        SUM(CASE WHEN pl.PRL_FIL BETWEEN 2 AND 6 THEN {stock_qty_expr} ELSE 0 END) as saldo_lojas
    FROM raw_produtolocal pl
    JOIN raw_produto p ON p.PRO_EMP = pl.PRL_EMP AND p.PRO_COD = pl.PRL_PRO
    JOIN raw_colecao c ON c.CLO_COD = p.PRO_CLO
    WHERE c.CLO_COD IN (69, 71, 76)
    GROUP BY UPPER(TRIM(p.PRO_NOM)), c.CLO_COD
    """
    cursor = conn.cursor()
    return cursor.execute(sql).fetchall()


def main():
    print(f"Lendo base {DB_PATH.name}...")
    with sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True) as conn:
        sales_rows = query_sales_by_model(conn)
        stock_rows = query_current_stock(conn)

    # Agrupar vendas
    # modelo -> clo_cod -> mes -> qtd
    model_sales = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    season_totals = defaultdict(lambda: defaultdict(float))

    for model, clo_cod, clo_nom, mes, qtd in sales_rows:
        model_sales[model][clo_cod][mes] += qtd
        season_totals[clo_cod][mes] += qtd

    # Agrupar estoque
    model_stock = defaultdict(lambda: {"total": 0.0, "matriz": 0.0, "lojas": 0.0})
    for model, clo_cod, saldo_tot, saldo_matriz, saldo_lojas in stock_rows:
        # Se o modelo existe em 26/27 ou 25/26, acumular
        model_stock[model]["total"] += max(saldo_tot, 0)
        model_stock[model]["matriz"] += max(saldo_matriz, 0)
        model_stock[model]["lojas"] += max(saldo_lojas, 0)

    print("\n=== Totais Mensais por Colecao de Verao ===")
    for clo_cod in [69, 71, 76]:
        clo_nom = {69: "VERÃO 24/25", 71: "VERÃO 25/26", 76: "VERAO 26/27"}[clo_cod]
        print(f"\nColecao {clo_nom} (CLO {clo_cod}):")
        tot = sum(season_totals[clo_cod].values())
        print(f"  Vendas totais observadas: {tot:,.0f} pecas")
        for mes in sorted(season_totals[clo_cod].keys()):
            if "2024-09" <= mes <= "2025-04" or "2025-09" <= mes <= "2026-04" or mes >= "2026-08":
                print(f"    {mes}: {season_totals[clo_cod][mes]:>6,.0f} pecas")

    # Analise das pecas da ultima colecao de verao
    # Consideramos as pecas presentes em VERAO 25/26 (ultima temporada completa)
    # e VERAO 26/27 (temporada corrente)
    models_25_26 = {m for m in model_sales if 71 in model_sales[m]}
    models_26_27 = {m for m in model_sales if 76 in model_sales[m]}
    all_summer_models = sorted(models_25_26 | models_26_27)

    print(f"\nTotal de modelos de verao mapeados: {len(all_summer_models)}")
    print(f"Modelos em 25/26: {len(models_25_26)} | Modelos em 26/27: {len(models_26_27)}")

    # Calcular para cada modelo:
    # 1. Vendas no pico Dez/25 a Mar/26 (em VERAO 25/26)
    # 2. Vendas recentes Ago/26 a Out/26 (em VERAO 26/27 e 25/26)
    # 3. Projecao central Dez/26 a Mar/27
    model_projections = []
    
    # Sazonalidade geral do Verao 25/26:
    # Set+Out/2025 = 1.749 + 2.644 = 4.393 pecas
    # Dez/25 a Mar/26 = 4.007 + 3.268 + 565 + 325 = 8.165 pecas
    # Fator de expansao sazonal pico / pre-temporada: 8.165 / 4.393 = 1.8586
    # Em 26/27: Set+Out/2026 (ate 21/10) = 1.792 + 771 = 2.563 pecas
    
    FATOR_SAZONAL_CENTRAL = 1.8586
    FATOR_CONSERVADOR = 1.40
    FATOR_OTIMISTA = 2.20

    total_base_25_26_dez_mar = 0.0
    total_proj_central = 0.0
    total_proj_menor = 0.0
    total_proj_maior = 0.0
    total_estoque_atual = 0.0
    total_necessidade_liquida = 0.0

    for m in all_summer_models:
        # Vendas Dez/25 a Mar/26
        s_dez_mar_25_26 = sum(model_sales[m][71].get(mes, 0.0) for mes in ["2025-12", "2026-01", "2026-02", "2026-03"])
        # Vendas recentes Ago a Out/26
        s_recentes_26 = (
            sum(model_sales[m][76].get(mes, 0.0) for mes in ["2026-08", "2026-09", "2026-10"]) +
            sum(model_sales[m][71].get(mes, 0.0) for mes in ["2026-08", "2026-09", "2026-10"])
        )

        # Projecao:
        # Se tem vendas no verao 25/26, combina o historico com o giro recente
        if s_dez_mar_25_26 > 0 and s_recentes_26 > 0:
            # Projecao combinada: 50% baseado no ano anterior e 50% baseado no giro recente ajustado pelo fator sazonal
            proj_recente = s_recentes_26 * (FATOR_SAZONAL_CENTRAL / 1.2)
            proj_central = 0.5 * s_dez_mar_25_26 + 0.5 * proj_recente
        elif s_dez_mar_25_26 > 0:
            proj_central = s_dez_mar_25_26
        else:
            # Modelo novo de 26/27
            proj_central = s_recentes_26 * FATOR_SAZONAL_CENTRAL

        # Cenarios
        proj_central = max(round(proj_central), 5) if proj_central > 2 else 0
        proj_menor = max(round(proj_central * 0.75), 0)
        proj_maior = round(proj_central * 1.35)

        stock_tot = model_stock[m]["total"]
        stock_lojas = model_stock[m]["lojas"]
        necessidade_liquida = max(proj_central - stock_tot, 0)
        excedente = max(stock_tot - proj_central, 0)

        total_base_25_26_dez_mar += s_dez_mar_25_26
        total_proj_central += proj_central
        total_proj_menor += proj_menor
        total_proj_maior += proj_maior
        total_estoque_atual += stock_tot
        total_necessidade_liquida += necessidade_liquida

        model_projections.append({
            "modelo": m,
            "vendas_dez_mar_25_26": s_dez_mar_25_26,
            "vendas_recentes_ago_out_26": s_recentes_26,
            "projecao_menor": proj_menor,
            "projecao_central": proj_central,
            "projecao_maior": proj_maior,
            "estoque_atual_total": stock_tot,
            "estoque_atual_lojas": stock_lojas,
            "necessidade_liquida": necessidade_liquida,
            "excedente": excedente,
        })

    model_projections.sort(key=lambda x: x["projecao_central"], reverse=True)

    print("\n=======================================================")
    print("RESUMO CONSOLIDADO - TEMPORADA VERAO DEZ/2026 A MAR/2027")
    print("=======================================================")
    print(f"Modelos analisados: {len(model_projections)}")
    print(f"Referencia Real Dez/25 - Mar/26 (Verão 25/26): {total_base_25_26_dez_mar:,.0f} pecas")
    print(f"Cenario Conservador (Menor): {total_proj_menor:,.0f} pecas")
    print(f"Cenario Central Indicativo:  {total_proj_central:,.0f} pecas")
    print(f"Cenario Otimista (Maior):    {total_proj_maior:,.0f} pecas")
    print(f"Estoque Atual Exportado:     {total_estoque_atual:,.0f} pecas")
    print(f"Necessidade Liquida Central: {total_necessidade_liquida:,.0f} pecas")

    # Salvar resultado em JSON e CSV
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    summary_data = {
        "periodo_previsao": "2026-12-01 a 2027-03-31",
        "dias": 121,
        "meses": ["2026-12", "2027-01", "2027-02", "2027-03"],
        "curva_sazonal_esperada": {
            "dezembro_2026": {"percentual": 46.0, "pecas_cenario_central": round(total_proj_central * 0.46)},
            "janeiro_2027":  {"percentual": 40.0, "pecas_cenario_central": round(total_proj_central * 0.40)},
            "fevereiro_2027":{"percentual": 10.0, "pecas_cenario_central": round(total_proj_central * 0.10)},
            "marco_2027":    {"percentual": 4.0,  "pecas_cenario_central": round(total_proj_central * 0.04)},
        },
        "totais": {
            "referencia_real_anterior_25_26": total_base_25_26_dez_mar,
            "cenario_menor": total_proj_menor,
            "cenario_central": total_proj_central,
            "cenario_maior": total_proj_maior,
            "estoque_atual_exportado": total_estoque_atual,
            "necessidade_liquida_producao": total_necessidade_liquida,
        },
        "modelos": model_projections,
    }

    with (OUTPUT_DIR / "resumo_verao_dez2026_mar2027.json").open("w", encoding="utf-8") as f:
        json.dump(summary_data, f, ensure_ascii=False, indent=2)

    import csv
    with (OUTPUT_DIR / "projecao_modelos_verao.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "modelo", "vendas_dez_mar_25_26", "vendas_recentes_ago_out_26",
            "projecao_menor", "projecao_central", "projecao_maior",
            "estoque_atual_total", "estoque_atual_lojas", "necessidade_liquida", "excedente"
        ])
        writer.writeheader()
        writer.writerows(model_projections)

    print(f"\nResultados salvos em: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
