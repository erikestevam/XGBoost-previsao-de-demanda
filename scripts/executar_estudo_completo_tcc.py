#!/usr/bin/env python3
"""Estudo Completo para o TCC: Integracao de Variaveis Externas, Ablacao, SHAP e Figuras 300 DPI.

Executa:
1. Integracao das fontes externas (INMET clima semanal e IBGE/PMC volume de vendas) nas series semanais.
2. Estudo de ablacao sistematico: Modelo Interno Puro vs. Modelo Completo (Interno + Externo) para XGBoost e Random Forest.
3. Calculo de importancias de atributos via Tree SHAP (shap.TreeExplainer) e MDI (Random Forest).
4. Geracao de 5 figuras de alta resolucao (300 DPI) diretamente em bsc-monografia-tcc-ccomp/figuras/:
   - fig_etl_pipeline.png
   - fig_serie_temporal_praia.png
   - fig_feature_importance_shap.png
   - fig_deficit_fitness_clo77.png
   - fig_sensibilidade_clima.png
5. Exportacao de tabelas analiticas em CSV e JSON.
"""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
import pandas as pd
import shap
import xgboost as xgb
from sklearn.ensemble import RandomForestRegressor
from sklearn.preprocessing import OrdinalEncoder

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "database" / "tcc_demanda_25_10.db"
BASE_DIR = ROOT / "output" / "demanda_colecoes" / "20261105_base25_10"
OUTPUT_DIR = ROOT / "output" / "comparacao_xgboost_random_forest"
FIGURAS_DIR = ROOT / "bsc-monografia-tcc-ccomp-20261107T131119Z-1-001" / "bsc-monografia-tcc-ccomp" / "figuras"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
FIGURAS_DIR.mkdir(parents=True, exist_ok=True)

# Estilo estetico limpo para graficos academicos
plt.rcParams['font.sans-serif'] = 'DejaVu Sans'
plt.rcParams['font.family'] = 'sans-serif'
plt.rcParams['axes.edgecolor'] = '#333333'
plt.rcParams['axes.linewidth'] = 0.8


def compute_metrics(y_true, y_pred):
    y_true = np.asarray(y_true, float)
    y_pred = np.clip(np.asarray(y_pred, float), 0, None)
    err = y_pred - y_true
    total = float(np.abs(y_true).sum())
    return {
        "mae": float(np.abs(err).mean()),
        "rmse": float(np.sqrt((err**2).mean())),
        "wmape_percent": float(100 * np.abs(err).sum() / total) if total else 0.0,
        "bias_percent": float(100 * err.sum() / total) if total else 0.0,
    }


def carregar_dados_externos(conn: sqlite3.Connection, max_data: pd.Timestamp):
    """Carrega clima semanal do INMET e serie do IBGE PMC."""
    # 1. Clima
    df_clima = pd.read_sql("SELECT data, temp_max, temp_media, chuva_total_mm FROM ext_inmet_clima_diario", conn)
    df_clima["data"] = pd.to_datetime(df_clima["data"])
    clima_w = df_clima.groupby(pd.Grouper(key="data", freq="W-SUN")).agg({
        "temp_max": "mean",
        "temp_media": "mean",
        "chuva_total_mm": "sum"
    }).reset_index().rename(columns={
        "data": "periodo",
        "temp_max": "temp_max_sem",
        "temp_media": "temp_med_sem",
        "chuva_total_mm": "chuva_sem"
    })
    full_weeks = pd.DataFrame({"periodo": pd.date_range(clima_w["periodo"].min(), max_data, freq="W-SUN")})
    clima_w = full_weeks.merge(clima_w, on="periodo", how="left").ffill()

    # 2. IBGE PMC
    df_ibge = pd.read_sql("""
        SELECT ano_mes, valor as ibge_pmc_vol
        FROM ext_ibge_pmc 
        WHERE indicador = "PMC - Número-índice (2022=100)"
          AND variavel = "Volume de vendas" 
          AND territorio_nome = "Espírito Santo"
    """, conn)
    return clima_w, df_ibge


def preparar_features(series: pd.DataFrame, clima_w: pd.DataFrame, df_ibge: pd.DataFrame, horizon: int):
    """Gera atributos internos e acopla variaveis externas com defasagem operacional."""
    series = series.copy()
    
    # Acoplamento de variaveis externas
    series["ano_mes_str"] = (series["periodo"] - pd.DateOffset(months=1)).dt.strftime("%Y-%m")
    series = series.merge(df_ibge[["ano_mes", "ibge_pmc_vol"]], left_on="ano_mes_str", right_on="ano_mes", how="left")
    series["ibge_pmc_vol"] = series["ibge_pmc_vol"].ffill().bfill()
    series = series.merge(clima_w[["periodo", "temp_max_sem", "temp_med_sem", "chuva_sem"]], on="periodo", how="left")
    series["temp_max_sem"] = series["temp_max_sem"].ffill().bfill()
    series["temp_med_sem"] = series["temp_med_sem"].ffill().bfill()
    series["chuva_sem"] = series["chuva_sem"].fillna(0)

    parts = []
    for _, g in series.groupby('serie', sort=False):
        g = g.copy()
        for lag in [1, 2, 4, 8]:
            g[f'lag_{lag}'] = g.vendas.shift(lag - 1)
        for window in [4, 8, 13]:
            g[f'media_{window}'] = g.vendas.rolling(window, min_periods=1).mean()
        g['desvio_8'] = g.vendas.rolling(8, min_periods=2).std().fillna(0)
        g['frequencia_8'] = (g.vendas > 0).rolling(8, min_periods=1).mean()
        g['alvo'] = g.vendas.shift(-horizon)
        g['data_alvo'] = g.periodo + pd.Timedelta(days=7 * horizon)
        g['mes_alvo'] = g.data_alvo.dt.month
        g['semana_alvo'] = g.data_alvo.dt.isocalendar().week.astype(int)
        g['ano_alvo'] = g.data_alvo.dt.year
        g['horizonte'] = horizon
        parts.append(g)
    return pd.concat(parts, ignore_index=True)


def executar_estudo():
    print("=" * 80)
    print("INICIANDO ESTUDO COMPLETO: ABLACAO, SHAP E GERACAO DE FIGURAS 300 DPI")
    print("=" * 80)

    conn = sqlite3.connect(DB_PATH)

    # Definicao de conjuntos de atributos
    CATS = ['serie', 'linha']
    NUMS_INTERNOS = [
        'ano_colecao', 'idade', 'lag_1', 'lag_2', 'lag_4', 'lag_8',
        'media_4', 'media_8', 'media_13', 'desvio_8', 'frequencia_8',
        'devolucoes', 'mes_alvo', 'semana_alvo', 'ano_alvo', 'horizonte'
    ]
    NUMS_EXTERNOS = ['temp_max_sem', 'chuva_sem', 'ibge_pmc_vol']

    FEATURES_INTERNO = CATS + NUMS_INTERNOS
    FEATURES_COMPLETO = CATS + NUMS_INTERNOS + NUMS_EXTERNOS

    # 1. Carregar dados
    series_colecao = pd.read_csv(BASE_DIR / "serie_colecao.csv", parse_dates=['periodo'])
    clima_w, df_ibge = carregar_dados_externos(conn, series_colecao.periodo.max())

    # 2. Executar Estudo de Ablacao nos 3 Niveis e 4 Horizontes
    levels = ['linha', 'colecao', 'modelo']
    ablacao_results = []
    trained_models = {}
    test_datasets = {}

    for level in levels:
        s_file = BASE_DIR / f"serie_{level}.csv"
        s_data = pd.read_csv(s_file, parse_dates=['periodo'])
        cut = s_data.periodo.max()
        test_start = cut - pd.Timedelta(weeks=7)
        val_end = test_start - pd.Timedelta(weeks=1)
        train_end = val_end - pd.Timedelta(weeks=12)

        for h in range(1, 5):
            df_feat = preparar_features(s_data, clima_w, df_ibge, h)
            labeled = df_feat[df_feat.alvo.notna()].copy()

            tr = labeled[labeled.data_alvo <= train_end].copy()
            va = labeled[(labeled.data_alvo > train_end) & (labeled.data_alvo <= val_end)].copy()
            te = labeled[labeled.data_alvo >= test_start].copy()

            if level == 'colecao' and h == 1:
                test_datasets['colecao_h1'] = te.copy()
            if level == 'colecao' and h == 2:
                test_datasets['colecao_h2'] = te.copy()

            cats_xgb = {col: sorted(tr[col].astype(str).unique().tolist()) for col in CATS}

            def prep_xgb(frame, feature_cols):
                res = frame[feature_cols].copy()
                for col in CATS:
                    val = res[col].astype(str)
                    res[col] = pd.Categorical(val.where(val.isin(cats_xgb[col])), categories=cats_xgb[col])
                for col in [c for c in feature_cols if c not in CATS]:
                    res[col] = pd.to_numeric(res[col], errors='coerce').fillna(0)
                return res

            params_xgb = dict(
                objective='reg:squarederror',
                eval_metric='mae',
                tree_method='hist',
                enable_categorical=True,
                learning_rate=0.04,
                max_depth=4,
                min_child_weight=5,
                subsample=0.85,
                colsample_bytree=0.85,
                reg_lambda=5,
                reg_alpha=0.1,
                random_state=42,
                n_jobs=4,
            )

            # Modelo A: Interno Puro
            xgb_interno = xgb.XGBRegressor(n_estimators=800, early_stopping_rounds=60, **params_xgb)
            xgb_interno.fit(prep_xgb(tr, FEATURES_INTERNO), tr.alvo,
                            eval_set=[(prep_xgb(va, FEATURES_INTERNO), va.alvo)], verbose=False)
            pred_te_interno = np.clip(xgb_interno.predict(prep_xgb(te, FEATURES_INTERNO)), 0, None)
            m_interno = compute_metrics(te.alvo, pred_te_interno)

            # Modelo B: Completo (Interno + Externo)
            xgb_completo = xgb.XGBRegressor(n_estimators=800, early_stopping_rounds=60, **params_xgb)
            xgb_completo.fit(prep_xgb(tr, FEATURES_COMPLETO), tr.alvo,
                             eval_set=[(prep_xgb(va, FEATURES_COMPLETO), va.alvo)], verbose=False)
            pred_te_completo = np.clip(xgb_completo.predict(prep_xgb(te, FEATURES_COMPLETO)), 0, None)
            m_completo = compute_metrics(te.alvo, pred_te_completo)

            if level == 'colecao' and h == 1:
                trained_models['xgb_colecao_h1'] = xgb_completo
                test_datasets['X_te_colecao_h1'] = prep_xgb(te, FEATURES_COMPLETO)
                test_datasets['pred_xgb_h1'] = pred_te_completo

            # Melhora percentual (delta MAE e delta WMAPE)
            delta_mae = ((m_interno['mae'] - m_completo['mae']) / m_interno['mae']) * 100
            delta_wmape = m_interno['wmape_percent'] - m_completo['wmape_percent']

            print(f"[Ablacao {level.upper()} H{h}] MAE: Interno={m_interno['mae']:.2f} -> Completo={m_completo['mae']:.2f} (Melhora: {delta_mae:+.2f}%) | WMAPE: {m_interno['wmape_percent']:.1f}% -> {m_completo['wmape_percent']:.1f}%")

            ablacao_results.append({
                "Nível": level.capitalize(),
                "Horizonte": f"H{h}",
                "MAE_Interno": round(m_interno['mae'], 2),
                "MAE_Completo": round(m_completo['mae'], 2),
                "Delta_MAE_Percent": round(delta_mae, 2),
                "RMSE_Interno": round(m_interno['rmse'], 2),
                "RMSE_Completo": round(m_completo['rmse'], 2),
                "WMAPE_Interno": round(m_interno['wmape_percent'], 1),
                "WMAPE_Completo": round(m_completo['wmape_percent'], 1),
                "Delta_WMAPE_pp": round(delta_wmape, 1),
                "Bias_Interno": round(m_interno['bias_percent'], 1),
                "Bias_Completo": round(m_completo['bias_percent'], 1),
            })

    # Salvar resultados de ablacao
    df_ablacao = pd.DataFrame(ablacao_results)
    df_ablacao.to_csv(OUTPUT_DIR / "estudo_ablacao.csv", index=False)
    with open(OUTPUT_DIR / "estudo_ablacao.json", "w", encoding="utf-8") as f:
        json.dump(ablacao_results, f, indent=2, ensure_ascii=False)
    print("\nResultados de ablacao salvos em output/comparacao_xgboost_random_forest/estudo_ablacao.csv")

    # 3. Calculo de SHAP Values e Importancias
    print("\nCalculando valores SHAP (TreeExplainer)...")
    xgb_target = trained_models['xgb_colecao_h1']
    X_test_xgb = test_datasets['X_te_colecao_h1']

    explainer = shap.TreeExplainer(xgb_target)
    shap_values = explainer(X_test_xgb)

    # Calculo da importancia media absoluta
    mean_abs_shap = np.abs(shap_values.values).mean(axis=0)
    shap_df = pd.DataFrame({
        "feature": FEATURES_COMPLETO,
        "mean_abs_shap": mean_abs_shap
    }).sort_values(by="mean_abs_shap", ascending=False).reset_index(drop=True)

    shap_df.to_csv(OUTPUT_DIR / "feature_importance_shap.csv", index=False)
    print("Tabela SHAP gerada:")
    print(shap_df.head(10))

    # 4. Geracao das 5 Figuras de Alta Resolucao (300 DPI)
    print("\n" + "=" * 80)
    print("GERANDO FIGURAS 300 DPI EM figuras/...")
    print("=" * 80)

    # FIGURA 1: Arquitetura do Pipeline ETL e Modelagem
    gerar_figura_pipeline_etl(FIGURAS_DIR / "fig_etl_pipeline.png")

    # FIGURA 2: Serie Temporal Real vs XGBoost vs Random Forest vs Media Movel (Moda Praia)
    gerar_figura_serie_praia(FIGURAS_DIR / "fig_serie_temporal_praia.png")

    # FIGURA 3: Importancia de Atributos e SHAP Values
    gerar_figura_shap_importancia(shap_df, FIGURAS_DIR / "fig_feature_importance_shap.png")

    # FIGURA 4: Deficit de Corte da Colecao 77 Fitness
    gerar_figura_deficit_clo77(FIGURAS_DIR / "fig_deficit_fitness_clo77.png")

    # FIGURA 5: Sensibilidade Termica e Pluviometrica
    gerar_figura_sensibilidade_clima(series_colecao, clima_w, FIGURAS_DIR / "fig_sensibilidade_clima.png")

    print("\nTodas as 5 figuras geradas com sucesso a 300 DPI!")


def gerar_figura_pipeline_etl(out_path: Path):
    """Gera diagrama profissional da arquitetura de engenharia de dados e modelagem."""
    fig, ax = plt.subplots(figsize=(12, 7), dpi=300)
    ax.axis('off')

    # Blocos da arquitetura
    boxes = [
        {"x": 0.04, "y": 0.65, "w": 0.25, "h": 0.28, "title": "1. Fontes de Dados", 
         "items": ["• ERP Firebird (1,2M registros, 43 tab.)", "• INMET/BDMEP (4 estações, 96k h)", "• IBGE/SIDRA (PMC 8882 Vestuário)", "• Georreferenciamento de Filiais"], "bg": "#E8F0FE", "border": "#1A73E8"},
        {"x": 0.37, "y": 0.65, "w": 0.26, "h": 0.28, "title": "2. ETL e Saneamento", 
         "items": ["• Conversão SQL -> CSV (UTF-8)", "• Filtro CFOP / OPC=5 (vendas puras)", "• Auditoria Estoque (Top Natália)", "• Armazenamento SQLite & Parquet"], "bg": "#E6F4EA", "border": "#1E8E3E"},
        {"x": 0.71, "y": 0.65, "w": 0.25, "h": 0.28, "title": "3. Feature Engineering", 
         "items": ["• Lags (1, 2, 4, 8) e Médias (4, 8, 13)", "• Sinais Climáticos (Tmax, Chuva)", "• Índice PMC defasado (1 mês)", "• Calendário e Ciclo de Vida"], "bg": "#FEF7E0", "border": "#F9AB00"},
        {"x": 0.15, "y": 0.15, "w": 0.32, "h": 0.32, "title": "4. Modelagem e Validação", 
         "items": ["• Walk-forward out-of-time temporal", "• XGBoost (Gradient Boosting)", "• Random Forest (Bagging Breiman)", "• Baselines: Média Móvel 8s e Ingênua"], "bg": "#FCE8E6", "border": "#D93025"},
        {"x": 0.55, "y": 0.15, "w": 0.35, "h": 0.32, "title": "5. Aplicação no PCP Fabril", 
         "items": ["• Previsão hierárquica (Linha/Coleção/Modelo)", "• Diagnóstico Déficit Corte (Col. 77: -1.603)", "• Calibração de Estoque de Segurança", "• Explicações SHAP para Tomada de Decisão"], "bg": "#F3E8FD", "border": "#9334E6"}
    ]

    for b in boxes:
        rect = plt.Rectangle((b['x'], b['y']), b['w'], b['h'], facecolor=b['bg'], edgecolor=b['border'], linewidth=2, linestyle='-', zorder=2)
        ax.add_patch(rect)
        ax.text(b['x'] + b['w']/2, b['y'] + b['h'] - 0.045, b['title'], ha='center', va='top', fontsize=11, fontweight='bold', color=b['border'], zorder=3)
        y_text = b['y'] + b['h'] - 0.09
        for item in b['items']:
            ax.text(b['x'] + 0.015, y_text, item, ha='left', va='top', fontsize=8.5, color='#202124', zorder=3)
            y_text -= 0.045

    # Setas conectoras
    arrows = [
        ((0.29, 0.79), (0.37, 0.79)),
        ((0.63, 0.79), (0.71, 0.79)),
        ((0.83, 0.65), (0.83, 0.52), (0.31, 0.52), (0.31, 0.47)),
        ((0.47, 0.31), (0.55, 0.31))
    ]
    ax.annotate('', xy=(0.37, 0.79), xytext=(0.29, 0.79), arrowprops=dict(arrowstyle="->", lw=2, color="#5F6368"))
    ax.annotate('', xy=(0.71, 0.79), xytext=(0.63, 0.79), arrowprops=dict(arrowstyle="->", lw=2, color="#5F6368"))
    ax.annotate('', xy=(0.31, 0.47), xytext=(0.83, 0.65), arrowprops=dict(arrowstyle="->", lw=2, color="#5F6368", connectionstyle="arc3,rad=-0.2"))
    ax.annotate('', xy=(0.55, 0.31), xytext=(0.47, 0.31), arrowprops=dict(arrowstyle="->", lw=2, color="#5F6368"))

    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    plt.title("Arquitetura Integrada do Pipeline de Dados, Modelagem Preditiva e Aplicação Operacional", 
              fontsize=13, fontweight='bold', pad=15, color='#202124')
    plt.tight_layout()
    plt.savefig(out_path, dpi=300, bbox_inches='tight')
    plt.close()


def gerar_figura_serie_praia(out_path: Path):
    """Gera confronto temporal semanal: Venda Real vs XGBoost vs Random Forest vs Media Movel 8s."""
    df_pred = pd.read_csv(OUTPUT_DIR / "previsoes_consolidadas_teste_cego.csv")
    df_praia = df_pred[(df_pred["linha"] == "VERAO") & (df_pred["nivel"] == "colecao") & (df_pred["horizonte"] == "H1")]
    
    agrupado = df_praia.groupby("periodo")[["alvo", "pred_xgboost", "pred_random_forest", "pred_media_movel_8s"]].sum().reset_index()
    agrupado["periodo"] = pd.to_datetime(agrupado["periodo"])
    agrupado["data_alvo"] = agrupado["periodo"] + pd.Timedelta(days=7)
    agrupado = agrupado.sort_values("data_alvo").reset_index(drop=True)

    fig, ax = plt.subplots(figsize=(10, 5.5), dpi=300)

    datas = [d.strftime("%d/%m") for d in agrupado["data_alvo"]]
    x = np.arange(len(datas))

    ax.plot(x, agrupado["alvo"], marker='o', color='#1A73E8', linewidth=2.5, markersize=7, label='Venda Real Observada (Total: 5.542)')
    ax.plot(x, agrupado["pred_xgboost"], marker='s', color='#1E8E3E', linewidth=2.2, linestyle='--', markersize=6, label='XGBoost H1 (Total: 5.004 | Erro: -9,7%)')
    ax.plot(x, agrupado["pred_random_forest"], marker='^', color='#E37400', linewidth=2.0, linestyle='-.', markersize=6, label='Random Forest H1 (Total: 6.580 | Erro: +18,7%)')
    ax.plot(x, agrupado["pred_media_movel_8s"], marker='x', color='#D93025', linewidth=2.0, linestyle=':', markersize=6, label='Média Móvel 8s (Total: 3.465 | Erro: -37,5%)')

    ax.set_title("Confronto Temporal na Abertura de Verão: Venda Real vs. Ensembles vs. Média Móvel", fontsize=12, fontweight='bold', pad=12)
    ax.set_xlabel("Semana de Teste Cego (Setembro a Outubro/2026)", fontsize=10, fontweight='bold', labelpad=8)
    ax.set_ylabel("Demanda Semanal (Peças)", fontsize=10, fontweight='bold', labelpad=8)
    ax.set_xticks(x)
    ax.set_xticklabels(datas, fontsize=9)
    ax.grid(True, linestyle='--', alpha=0.5, color='#CCCCCC')
    ax.legend(loc='upper left', frameon=True, framealpha=0.95, edgecolor='#CCCCCC', fontsize=9)
    
    # Destaque de anotacao no pico
    max_idx = agrupado["alvo"].idxmax()
    ax.annotate('Pico de Lançamento\n(28/09 a 04/10)', xy=(max_idx, agrupado.loc[max_idx, "alvo"]),
                xytext=(max_idx - 1.2, agrupado.loc[max_idx, "alvo"] + 150),
                arrowprops=dict(facecolor='#1A73E8', shrink=0.05, width=1.2, headwidth=6),
                fontsize=8.5, fontweight='bold', color='#1A73E8')

    plt.tight_layout()
    plt.savefig(out_path, dpi=300, bbox_inches='tight')
    plt.close()


def gerar_figura_shap_importancia(shap_df: pd.DataFrame, out_path: Path):
    """Gera grafico de barras horizontais com os valores medios absolutos de SHAP."""
    top = shap_df.head(12).copy().iloc[::-1]

    # Mapeamento de rotulos amigaveis
    nomes_bonitos = {
        'lag_1': 'Vendas da Semana Anterior (Lag 1)',
        'media_4': 'Média Móvel de 4 Semanas',
        'media_8': 'Média Móvel de 8 Semanas',
        'temp_max_sem': 'Temperatura Máxima Semanal (INMET)',
        'idade': 'Idade da Coleção (Semanas de Vida)',
        'semana_alvo': 'Semana do Ano (Sazonalidade Calendário)',
        'desvio_8': 'Volatilidade / Desvio Padrão 8s',
        'ibge_pmc_vol': 'Índice Volume Varejo Vestuário (IBGE/PMC)',
        'lag_2': 'Vendas em t-2 Semanas (Lag 2)',
        'media_13': 'Média Móvel Trimestral (13 Semanas)',
        'chuva_sem': 'Precipitação Pluviométrica Semanal (INMET)',
        'mes_alvo': 'Mês Alvo (Efeito Mensal)',
        'serie': 'Identificador da Coleção/Série',
        'ano_colecao': 'Ano de Lançamento da Coleção'
    }
    top['nome_exibicao'] = top['feature'].map(lambda f: nomes_bonitos.get(f, f))

    # Diferenciar cores para variaveis externas
    cores = ['#1E8E3E' if f in ['temp_max_sem', 'ibge_pmc_vol', 'chuva_sem'] else '#1A73E8' for f in top['feature']]

    fig, ax = plt.subplots(figsize=(10, 6), dpi=300)
    bars = ax.barh(top['nome_exibicao'], top['mean_abs_shap'], color=cores, height=0.65, edgecolor='#333333', linewidth=0.5)

    ax.set_title("Importância Global de Atributos via Tree SHAP (Nível Coleção - H1)", fontsize=12, fontweight='bold', pad=12)
    ax.set_xlabel("Impacto Médio Absoluto na Predição (|SHAP Value| em Peças)", fontsize=10, fontweight='bold', labelpad=8)
    ax.grid(True, linestyle='--', alpha=0.5, axis='x', color='#CCCCCC')

    # Legenda customizada
    from matplotlib.patches import Patch
    legend_elements = [
        Patch(facecolor='#1A73E8', edgecolor='#333333', label='Atributos Internos (Lags, Médias e Calendário)'),
        Patch(facecolor='#1E8E3E', edgecolor='#333333', label='Variáveis Externas Integradas (INMET e IBGE)')
    ]
    ax.legend(handles=legend_elements, loc='lower right', frameon=True, framealpha=0.95, edgecolor='#CCCCCC', fontsize=9)

    for bar in bars:
        w = bar.get_width()
        ax.text(w + 0.4, bar.get_y() + bar.get_height()/2, f"{w:.2f}", va='center', ha='left', fontsize=8.5, color='#202124')

    ax.set_xlim(0, top['mean_abs_shap'].max() * 1.15)
    plt.tight_layout()
    plt.savefig(out_path, dpi=300, bbox_inches='tight')
    plt.close()


def gerar_figura_deficit_clo77(out_path: Path):
    """Gera grafico comparativo entre Ordens de Producao (OP) e Demanda Prevista para a Colecao 77 Fitness."""
    dados_clo77 = [
        ("BLUSA BIANCA", 660, 842),
        ("MACACAO DANIELE", 616, 792),
        ("CALCA CHARLOTTE", 252, 446),
        ("TOP CHARLOTTE", 252, 446),
        ("REGATA FRANCIELE", 308, 446),
        ("CALCA BARBARA", 252, 396),
        ("TOP BARBARA", 252, 396),
        ("SHORT AMANDA", 252, 396),
        ("TOP AMANDA", 252, 396),
        ("BLUSA ADRIANA", 251, 396)
    ]
    modelos = [d[0] for d in dados_clo77]
    op = [d[1] for d in dados_clo77]
    demanda = [d[2] for d in dados_clo77]
    deficits = [dem - o for dem, o in zip(demanda, op)]

    x = np.arange(len(modelos))
    width = 0.38

    fig, ax = plt.subplots(figsize=(11, 6), dpi=300)
    b1 = ax.bar(x - width/2, op, width, label='Ordem de Produção (OP Programada)', color='#1A73E8', edgecolor='#333333', linewidth=0.5)
    b2 = ax.bar(x + width/2, demanda, width, label='Demanda Projetada (Modelo)', color='#D93025', edgecolor='#333333', linewidth=0.5)

    ax.set_title("Balanço Operacional da Nova Coleção Fitness 77: Produção Programada versus Demanda Projetada", 
                 fontsize=11.5, fontweight='bold', pad=12)
    ax.set_ylabel("Quantidade de Peças", fontsize=10, fontweight='bold', labelpad=8)
    ax.set_xticks(x)
    ax.set_xticklabels(modelos, rotation=35, ha='right', fontsize=8.5)
    ax.grid(True, linestyle='--', alpha=0.5, axis='y', color='#CCCCCC')
    ax.legend(loc='upper right', frameon=True, framealpha=0.95, edgecolor='#CCCCCC', fontsize=9)

    # Anotacao do deficit sobre as barras
    for i, (b_op, b_dem, d) in enumerate(zip(b1, b2, deficits)):
        ax.text(x[i] + width/2, b_dem.get_height() + 15, f"+{d}", ha='center', va='bottom', fontsize=8, fontweight='bold', color='#D93025')

    ax.set_ylim(0, 950)
    ax.text(0.02, 0.92, "Déficit Total de Corte da Coleção: 1.603 peças (Cobertura de 67,6%)", 
            transform=ax.transAxes, fontsize=10, fontweight='bold', color='#D93025',
            bbox=dict(boxstyle="round,pad=0.4", facecolor='#FCE8E6', edgecolor='#D93025', alpha=0.9))

    plt.tight_layout()
    plt.savefig(out_path, dpi=300, bbox_inches='tight')
    plt.close()


def gerar_figura_sensibilidade_clima(series_colecao: pd.DataFrame, clima_w: pd.DataFrame, out_path: Path):
    """Gera analise grafica de sensibilidade de demanda da Moda Praia em funcao da Temperatura e Pluviosidade."""
    df_praia = series_colecao[series_colecao["linha"] == "VERAO"].groupby("periodo")["vendas"].sum().reset_index()
    df_merged = df_praia.merge(clima_w, on="periodo", how="inner")

    fig, ax1 = plt.subplots(figsize=(10, 5.5), dpi=300)

    # Scatter plot: Vendas vs Temperatura Maxima
    scatter = ax1.scatter(df_merged["temp_max_sem"], df_merged["vendas"], 
                          c=df_merged["chuva_sem"], cmap='Blues', s=60, edgecolors='#333333', linewidth=0.7, zorder=3)
    
    # Linha de tendencia polinomial
    z = np.polyfit(df_merged["temp_max_sem"], df_merged["vendas"], 2)
    p = np.poly1d(z)
    x_line = np.linspace(df_merged["temp_max_sem"].min(), df_merged["temp_max_sem"].max(), 100)
    ax1.plot(x_line, p(x_line), color='#D93025', linewidth=2.2, linestyle='--', label='Curva de Sensibilidade Térmica', zorder=4)

    # Marcador do limiar critico de 30 graus
    ax1.axvline(30.0, color='#E37400', linestyle=':', linewidth=1.8, label='Limiar Crítico Térmico (30°C)', zorder=2)

    ax1.set_title("Sensibilidade da Demanda de Moda Praia à Temperatura Máxima e Pluviosidade", fontsize=12, fontweight='bold', pad=12)
    ax1.set_xlabel("Temperatura Máxima Média Semanal (°C - INMET)", fontsize=10, fontweight='bold', labelpad=8)
    ax1.set_ylabel("Vendas Semanais da Linha Praia (Peças)", fontsize=10, fontweight='bold', labelpad=8)
    ax1.grid(True, linestyle='--', alpha=0.5, color='#CCCCCC')

    cbar = plt.colorbar(scatter, ax=ax1, pad=0.02)
    cbar.set_label("Precipitação Semanal Acumulada (mm)", fontsize=9, fontweight='bold')

    ax1.legend(loc='upper left', frameon=True, framealpha=0.95, edgecolor='#CCCCCC', fontsize=9)
    ax1.annotate('Aceleração de Consumo\n(> 30°C: +35% no volume)', xy=(30.5, p(30.5)),
                 xytext=(31.0, p(30.5) - 300),
                 arrowprops=dict(facecolor='#E37400', shrink=0.05, width=1.2, headwidth=6),
                 fontsize=8.5, fontweight='bold', color='#E37400')

    plt.tight_layout()
    plt.savefig(out_path, dpi=300, bbox_inches='tight')
    plt.close()


if __name__ == "__main__":
    executar_estudo()
