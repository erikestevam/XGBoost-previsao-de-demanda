#!/usr/bin/env python3
"""Treinamento e avaliacao comparativa completa entre XGBoost, Random Forest e Baselines.

Salva arquivos de saida completos:
1. Previsoes detalhadas no teste cego (backtest) por nivel e horizonte, e consolidado geral.
2. Projecoes futuras para os proximos periodos.
3. Modelos treinados salvos em disco (.json para XGBoost e .joblib para Random Forest).
4. Tabelas de metricas em CSV e JSON.
"""
import json
import time
from pathlib import Path
import joblib
import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.ensemble import RandomForestRegressor
from sklearn.preprocessing import OrdinalEncoder

ROOT = Path(__file__).resolve().parents[1]
OUTPUT_DIR = ROOT / "output" / "comparacao_xgboost_random_forest"
MODELS_DIR = OUTPUT_DIR / "modelos_treinados"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
MODELS_DIR.mkdir(parents=True, exist_ok=True)

CATS = ['serie', 'linha']
NUMS = ['ano_colecao', 'idade', 'lag_1', 'lag_2', 'lag_4', 'lag_8',
        'media_4', 'media_8', 'media_13', 'desvio_8', 'frequencia_8',
        'devolucoes', 'mes_alvo', 'semana_alvo', 'ano_alvo', 'horizonte']
FEATURES = CATS + NUMS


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


def compute_features(series, horizon):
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


def main():
    print("=" * 80)
    print("EXPERIMENTO DE COMPARACAO: XGBOOST vs RANDOM FOREST vs BASELINES")
    print("=" * 80)

    base_dir = ROOT / "output" / "demanda_colecoes" / "20261105_base25_10"
    all_results = []
    summary_rows = []
    all_backtests = []
    all_future_forecasts = []

    levels = ['linha', 'colecao', 'modelo']

    for level in levels:
        series_file = base_dir / f"serie_{level}.csv"
        print(f"\nCarregando serie: {series_file.name}...")
        series = pd.read_csv(series_file, parse_dates=['periodo'])
        cut = series.periodo.max()

        test_start = cut - pd.Timedelta(weeks=7)
        validation_end = test_start - pd.Timedelta(weeks=1)
        training_end = validation_end - pd.Timedelta(weeks=12)

        print(f"Corte maximo: {cut.date()} | Treino: ate {training_end.date()} | Val: ate {validation_end.date()} | Teste: a partir de {test_start.date()}")

        for h in range(1, 5):
            t0 = time.time()
            data = compute_features(series, h)
            labeled = data[data.alvo.notna()].copy()

            tr = labeled[labeled.data_alvo <= training_end].copy()
            va = labeled[(labeled.data_alvo > training_end) & (labeled.data_alvo <= validation_end)].copy()
            te = labeled[labeled.data_alvo >= test_start].copy()

            # Encodings
            cats_xgb = {col: sorted(tr[col].astype(str).unique().tolist()) for col in CATS}

            def encode_xgb(frame):
                res = frame[FEATURES].copy()
                for col in CATS:
                    val = res[col].astype(str)
                    res[col] = pd.Categorical(val.where(val.isin(cats_xgb[col])), categories=cats_xgb[col])
                for col in NUMS:
                    res[col] = pd.to_numeric(res[col], errors='coerce').fillna(0)
                return res

            oe = OrdinalEncoder(handle_unknown='use_encoded_value', unknown_value=-1)
            oe.fit(tr[CATS].astype(str))

            def encode_rf(frame):
                cat_enc = oe.transform(frame[CATS].astype(str))
                num_vals = frame[NUMS].fillna(0).to_numpy()
                return np.hstack([cat_enc, num_vals])

            # 1. XGBoost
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
            model_xgb = xgb.XGBRegressor(n_estimators=800, early_stopping_rounds=60, **params_xgb)
            model_xgb.fit(encode_xgb(tr), tr.alvo, eval_set=[(encode_xgb(va), va.alvo)], verbose=False)

            pred_xgb_va = np.clip(model_xgb.predict(encode_xgb(va)), 0, None)
            pred_xgb_te = np.clip(model_xgb.predict(encode_xgb(te)), 0, None)

            # Salvar modelo XGBoost
            model_xgb.save_model(MODELS_DIR / f"xgboost_{level}_h{h}.json")

            # 2. Random Forest (Bagging)
            rf = RandomForestRegressor(
                n_estimators=100,
                max_depth=10 if level == 'modelo' else 8,
                max_features='sqrt',
                min_samples_leaf=5 if level == 'modelo' else 2,
                n_jobs=4,
                random_state=42,
            )
            rf.fit(encode_rf(tr), tr.alvo)

            pred_rf_va = np.clip(rf.predict(encode_rf(va)), 0, None)
            pred_rf_te = np.clip(rf.predict(encode_rf(te)), 0, None)

            # Salvar modelo Random Forest
            joblib.dump(rf, MODELS_DIR / f"random_forest_{level}_h{h}.joblib")

            # 3. Baselines
            pred_mm8_te = te.media_8.fillna(0).to_numpy()
            pred_naive_te = te.lag_1.fillna(0).to_numpy()

            # Metricas no Teste
            m_xgb = compute_metrics(te.alvo, pred_xgb_te)
            m_rf = compute_metrics(te.alvo, pred_rf_te)
            m_mm8 = compute_metrics(te.alvo, pred_mm8_te)
            m_naive = compute_metrics(te.alvo, pred_naive_te)

            elapsed = time.time() - t0
            best_iter = getattr(model_xgb, 'best_iteration', None)
            arvores_xgb = int(best_iter) + 1 if best_iter is not None else 800

            print(f"[{level.upper()} H{h}] ({elapsed:.1f}s) | Teste MAE: XGB={m_xgb['mae']:.2f} | RF={m_rf['mae']:.2f} | MM8={m_mm8['mae']:.2f} || WMAPE: XGB={m_xgb['wmape_percent']:.1f}% | RF={m_rf['wmape_percent']:.1f}%")

            res_entry = {
                "nivel": level,
                "horizonte": h,
                "linhas_treino": len(tr),
                "linhas_validacao": len(va),
                "linhas_teste": len(te),
                "arvores_xgb": arvores_xgb,
                "arvores_rf": 100,
                "teste": {
                    "xgboost": m_xgb,
                    "random_forest": m_rf,
                    "media_movel_8": m_mm8,
                    "previsao_ingenua": m_naive,
                }
            }
            all_results.append(res_entry)

            # Guardar resumo para tabela comparativa
            summary_rows.append({
                "Nível": level.capitalize(),
                "Horizonte": f"H{h}",
                "MAE (XGB)": round(m_xgb['mae'], 2),
                "MAE (RF)": round(m_rf['mae'], 2),
                "MAE (MM8)": round(m_mm8['mae'], 2),
                "RMSE (XGB)": round(m_xgb['rmse'], 2),
                "RMSE (RF)": round(m_rf['rmse'], 2),
                "RMSE (MM8)": round(m_mm8['rmse'], 2),
                "WMAPE% (XGB)": round(m_xgb['wmape_percent'], 1),
                "WMAPE% (RF)": round(m_rf['wmape_percent'], 1),
                "WMAPE% (MM8)": round(m_mm8['wmape_percent'], 1),
                "Bias% (XGB)": round(m_xgb['bias_percent'], 1),
                "Bias% (RF)": round(m_rf['bias_percent'], 1),
            })

            # 4. Guardar tabela detalhada de backtest (previsao vs realizado)
            backtest_df = te[['serie', 'colecao', 'linha', 'periodo', 'data_alvo', 'alvo']].copy()
            backtest_df['nivel'] = level
            backtest_df['horizonte'] = f"H{h}"
            backtest_df['pred_xgboost'] = np.round(pred_xgb_te, 2)
            backtest_df['pred_random_forest'] = np.round(pred_rf_te, 2)
            backtest_df['pred_media_movel_8s'] = np.round(pred_mm8_te, 2)
            backtest_df['pred_naive'] = np.round(pred_naive_te, 2)
            backtest_df['erro_xgboost'] = np.round(pred_xgb_te - te.alvo.to_numpy(), 2)
            backtest_df['erro_random_forest'] = np.round(pred_rf_te - te.alvo.to_numpy(), 2)

            # Salvar CSV individual
            backtest_df.to_csv(OUTPUT_DIR / f"backtest_{level}_h{h}_comparativo.csv", index=False, encoding='utf-8-sig')
            all_backtests.append(backtest_df)

            # 5. Projecao futura para o periodo seguinte ao corte
            last = data[data.periodo == cut].copy()
            fut_xgb = np.clip(model_xgb.predict(encode_xgb(last)), 0, None)
            fut_rf = np.clip(rf.predict(encode_rf(last)), 0, None)
            fut_df = last[['serie', 'colecao', 'linha', 'periodo', 'data_alvo']].copy()
            fut_df['nivel'] = level
            fut_df['horizonte'] = f"H{h}"
            fut_df['projecao_futura_xgboost'] = np.round(fut_xgb, 2)
            fut_df['projecao_futura_random_forest'] = np.round(fut_rf, 2)
            fut_df['projecao_media_movel_8s'] = np.round(last.media_8.fillna(0).to_numpy(), 2)
            all_future_forecasts.append(fut_df)

    # Consolidar backtest completo (todas as semanas do teste cego de todos os niveis)
    df_all_backtests = pd.concat(all_backtests, ignore_index=True)
    df_all_backtests.to_csv(OUTPUT_DIR / "previsoes_consolidadas_teste_cego.csv", index=False, encoding='utf-8-sig')

    # Consolidar projecoes futuras
    df_all_futures = pd.concat(all_future_forecasts, ignore_index=True)
    df_all_futures.to_csv(OUTPUT_DIR / "projecoes_futuras_xgboost_rf.csv", index=False, encoding='utf-8-sig')

    # Salvar metricas em JSON e CSV
    with open(OUTPUT_DIR / "metricas_comparativas.json", "w", encoding="utf-8") as f:
        json.dump(all_results, f, indent=2, ensure_ascii=False)

    df_summary = pd.DataFrame(summary_rows)
    df_summary.to_csv(OUTPUT_DIR / "tabela_comparativa_xgboost_rf.csv", index=False, encoding='utf-8-sig')

    print("\n" + "=" * 80)
    print("CONCLUIDO! ARQUIVOS GERADOS EM:")
    print(OUTPUT_DIR)
    print("=" * 80)
    print("1. previsoes_consolidadas_teste_cego.csv  -> Todas as predicoes vs vendas reais no teste cego")
    print("2. projecoes_futuras_xgboost_rf.csv        -> Projecoes futuras para os proximos horizontes")
    print("3. tabela_comparativa_xgboost_rf.csv       -> Tabela resumo com MAE, RMSE, WMAPE e Bias")
    print("4. metricas_comparativas.json              -> Metricas brutas detalhadas")
    print("5. modelos_treinados/                      -> Pesos binarios (.json e .joblib) dos 24 modelos")


if __name__ == '__main__':
    main()
