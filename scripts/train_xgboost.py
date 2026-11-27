#!/usr/bin/env python3
"""Treina e avalia XGBoost lendo diretamente as views do SQLite do TCC.

O alvo usado e a demanda liquida semanal limitada a zero, porque uma previsao
de demanda futura nao pode ser negativa. O script compara tres baselines, um
regressor direto e uma abordagem em duas etapas para demanda intermitente:

1. classificador: probabilidade de ocorrer demanda positiva;
2. regressor: quantidade esperada quando a demanda e positiva.

Os conjuntos sao lidos das views temporais existentes. Nenhum CSV de entrada e
criado. Modelos e metricas ficam em ``output/xgboost`` e as previsoes do melhor
modelo sao gravadas em ``ml_previsao``.
"""

from __future__ import annotations

import argparse
import json
import math
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "tcc_demanda_01_09.db"
DEFAULT_OUTPUT = ROOT / "output" / "xgboost"

VIEW_BY_SPLIT = {
    "treino": "vw_xgb_treino",
    "validacao": "vw_xgb_validacao",
    "teste": "vw_xgb_teste",
    "predicao": "vw_xgb_predicao_h1",
}

ID_COLUMNS = ["target_periodo", "variante_sk", "produto_sk", "filial_sk"]
TARGET = "target_demanda_h1"
CATEGORICAL_FEATURES = [
    "filial_sk",
    "modelo_codigo",
    "grupo_codigo",
    "colecao_codigo",
    "cor_codigo",
    "tamanho_posicao",
    "target_mes",
    "target_semana",
    "target_trimestre",
]
NUMERIC_FEATURES = [
    "target_ano",
    "feriados_semana",
    "demanda_lag_1",
    "demanda_lag_2",
    "demanda_lag_4",
    "demanda_lag_8",
    "media_movel_4",
    "media_movel_8",
    "devolucao_lag_1",
    "preco_lag_1",
    "estoque_lag_1",
    "dias_sem_estoque_lag_1",
    "ruptura_lag_1",
    "idade_produto_periodos",
]
ALL_FEATURES = CATEGORICAL_FEATURES + NUMERIC_FEATURES


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--model", choices=("both", "direct", "two-stage"), default="both")
    parser.add_argument("--n-estimators", type=int, default=500)
    parser.add_argument("--learning-rate", type=float, default=0.05)
    parser.add_argument("--max-depth", type=int, default=7)
    parser.add_argument("--early-stopping-rounds", type=int, default=50)
    parser.add_argument("--n-jobs", type=int, default=-1)
    parser.add_argument("--random-state", type=int, default=42)
    parser.add_argument("--no-write-predictions", action="store_true")
    parser.add_argument("--dry-run", action="store_true", help="Valida views e volumes sem treinar")
    return parser.parse_args()


def require_database(db_path: Path) -> dict[str, int]:
    if not db_path.is_file():
        raise SystemExit(f"Banco inexistente: {db_path}")
    with sqlite3.connect(db_path) as conn:
        views = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='view'")
        }
        missing = set(VIEW_BY_SPLIT.values()) - views
        if missing:
            raise SystemExit(
                "Views ausentes: " + ", ".join(sorted(missing))
                + ". Execute primeiro build_xgboost_dataset.py."
            )
        counts = {
            split: conn.execute(f'SELECT COUNT(*) FROM "{view}"').fetchone()[0]
            for split, view in VIEW_BY_SPLIT.items()
        }
        if not counts["treino"] or not counts["validacao"] or not counts["teste"]:
            raise SystemExit("Treino, validacao e teste precisam possuir registros")
        counts["negativos"] = conn.execute(
            "SELECT COUNT(*) FROM vw_xgb_dataset_h1 WHERE target_demanda_h1 < 0"
        ).fetchone()[0]
        counts["zeros"] = conn.execute(
            "SELECT COUNT(*) FROM vw_xgb_dataset_h1 WHERE target_demanda_h1 = 0"
        ).fetchone()[0]
        counts["total_rotulado"] = conn.execute(
            "SELECT COUNT(*) FROM vw_xgb_dataset_h1"
        ).fetchone()[0]
    return counts


def load_dependencies() -> tuple[Any, Any, Any]:
    try:
        import numpy as np
        import pandas as pd
        import xgboost as xgb
        import sklearn
    except ModuleNotFoundError as exc:
        package = exc.name or "dependencia"
        raise SystemExit(
            f"Biblioteca ausente: {package}. Instale com: "
            "python -m pip install pandas numpy xgboost scikit-learn"
        ) from exc
    return np, pd, xgb


def load_split(conn: sqlite3.Connection, pd: Any, split: str) -> Any:
    view = VIEW_BY_SPLIT[split]
    columns = list(dict.fromkeys(ID_COLUMNS + ALL_FEATURES))
    if split != "predicao":
        columns.append(TARGET)
    quoted = ",".join(f'"{column}"' for column in columns)
    return pd.read_sql_query(f'SELECT {quoted} FROM "{view}"', conn)


def prepare_features(pd: Any, frames: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Aplica categorias iguais e remove features totalmente vazias no treino."""
    for column in CATEGORICAL_FEATURES:
        values = frames["treino"][column].fillna("__AUSENTE__").astype(str)
        categories = sorted(values.unique().tolist())
        for frame in frames.values():
            encoded = frame[column].fillna("__AUSENTE__").astype(str)
            encoded = encoded.where(encoded.isin(categories))
            frame[column] = pd.Categorical(
                encoded, categories=categories
            )

    for column in NUMERIC_FEATURES:
        for frame in frames.values():
            frame[column] = pd.to_numeric(frame[column], errors="coerce")

    usable = [column for column in ALL_FEATURES if not frames["treino"][column].isna().all()]
    removed = sorted(set(ALL_FEATURES) - set(usable))
    if removed:
        print("Features removidas por estarem vazias no treino: " + ", ".join(removed))
    return {name: frame[usable] for name, frame in frames.items()}, usable


def metric_values(np: Any, observed: Any, predicted: Any) -> dict[str, float]:
    actual = np.asarray(observed, dtype=float)
    forecast = np.clip(np.asarray(predicted, dtype=float), 0, None)
    error = forecast - actual
    denominator = float(np.abs(actual).sum())
    return {
        "mae": float(np.mean(np.abs(error))),
        "rmse": float(np.sqrt(np.mean(np.square(error)))),
        "wmape_percent": float(100 * np.abs(error).sum() / denominator) if denominator else math.nan,
        "bias_percent": float(100 * error.sum() / denominator) if denominator else math.nan,
    }


def add_baselines(np: Any, frame: Any, target: Any, output: dict[str, Any]) -> None:
    predictions = {
        "baseline_zero": np.zeros(len(frame), dtype=float),
        "baseline_ultima_semana": np.clip(frame["demanda_lag_1"].fillna(0).to_numpy(float), 0, None),
        "baseline_media_movel_4": np.clip(frame["media_movel_4"].fillna(0).to_numpy(float), 0, None),
    }
    for name, values in predictions.items():
        output[name] = metric_values(np, target, values)


def common_parameters(args: argparse.Namespace) -> dict[str, Any]:
    return {
        "n_estimators": args.n_estimators,
        "learning_rate": args.learning_rate,
        "max_depth": args.max_depth,
        "min_child_weight": 5,
        "subsample": 0.8,
        "colsample_bytree": 0.8,
        "reg_alpha": 0.1,
        "reg_lambda": 1.0,
        "tree_method": "hist",
        "enable_categorical": True,
        "max_cat_to_onehot": 16,
        "early_stopping_rounds": args.early_stopping_rounds,
        "n_jobs": args.n_jobs,
        "random_state": args.random_state,
    }


def train_direct(xgb: Any, args: argparse.Namespace, x_train: Any, y_train: Any, x_val: Any, y_val: Any) -> Any:
    model = xgb.XGBRegressor(
        objective="reg:squarederror",
        eval_metric="mae",
        **common_parameters(args),
    )
    model.fit(x_train, y_train, eval_set=[(x_val, y_val)], verbose=False)
    return model


def train_two_stage(
    np: Any,
    xgb: Any,
    args: argparse.Namespace,
    x_train: Any,
    y_train: Any,
    x_val: Any,
    y_val: Any,
) -> tuple[Any, Any]:
    occurrence_train = (y_train > 0).astype(int)
    occurrence_val = (y_val > 0).astype(int)
    positive = int(occurrence_train.sum())
    negative = int(len(occurrence_train) - positive)
    if not positive:
        raise RuntimeError("Nao existem demandas positivas no treino")
    classifier = xgb.XGBClassifier(
        objective="binary:logistic",
        eval_metric="aucpr",
        scale_pos_weight=min(negative / positive, 100.0),
        **common_parameters(args),
    )
    classifier.fit(
        x_train,
        occurrence_train,
        eval_set=[(x_val, occurrence_val)],
        verbose=False,
    )

    train_mask = np.asarray(y_train > 0)
    val_mask = np.asarray(y_val > 0)
    amount = xgb.XGBRegressor(
        objective="reg:squarederror",
        eval_metric="mae",
        **common_parameters(args),
    )
    fit_options: dict[str, Any] = {"verbose": False}
    if val_mask.any():
        fit_options["eval_set"] = [(x_val.loc[val_mask], y_val.loc[val_mask])]
    amount.fit(x_train.loc[train_mask], y_train.loc[train_mask], **fit_options)
    return classifier, amount


def predict_two_stage(np: Any, classifier: Any, amount: Any, features: Any) -> Any:
    probability = classifier.predict_proba(features)[:, 1]
    positive_amount = np.clip(amount.predict(features), 0, None)
    return probability * positive_amount


def booster_importance(model: Any, model_name: str) -> list[dict[str, Any]]:
    scores = model.get_booster().get_score(importance_type="gain")
    return [
        {"modelo": model_name, "feature": feature, "ganho": float(gain)}
        for feature, gain in sorted(scores.items(), key=lambda item: item[1], reverse=True)
    ]


def save_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def write_predictions(
    db_path: Path,
    ids_test: Any,
    observed_test: Any,
    predicted_test: Any,
    ids_future: Any,
    predicted_future: Any,
    selected_name: str,
) -> tuple[int, int]:
    origin_test = f"XGBOOST_{selected_name.upper()}_TESTE"
    origin_future = f"XGBOOST_{selected_name.upper()}_H1"
    with sqlite3.connect(db_path, timeout=60) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        experiment = conn.execute(
            """SELECT experimento_id FROM cfg_experimento
               WHERE ativo=1 AND periodicidade='W' AND horizonte_periodos=1
               ORDER BY experimento_id DESC LIMIT 1"""
        ).fetchone()
        if not experiment:
            raise RuntimeError("Experimento semanal ativo nao encontrado em cfg_experimento")
        experiment_id = int(experiment[0])
        conn.execute(
            "DELETE FROM ml_previsao WHERE experimento_id=? AND origem_previsao IN (?,?)",
            (experiment_id, origin_test, origin_future),
        )
        test_rows = [
            (
                experiment_id,
                origin_test,
                str(row.target_periodo),
                int(row.variante_sk),
                int(row.filial_sk),
                float(prediction),
                float(observed),
                abs(float(prediction) - float(observed)),
            )
            for row, observed, prediction in zip(
                ids_test.itertuples(index=False), observed_test, predicted_test, strict=True
            )
        ]
        future_rows = [
            (
                experiment_id,
                origin_future,
                str(row.target_periodo),
                int(row.variante_sk),
                int(row.filial_sk),
                float(prediction),
                None,
                None,
            )
            for row, prediction in zip(ids_future.itertuples(index=False), predicted_future, strict=True)
        ]
        sql = """INSERT INTO ml_previsao
                 (experimento_id,origem_previsao,periodo_previsto,variante_sk,
                  filial_sk,demanda_prevista,demanda_observada,erro_absoluto)
                 VALUES (?,?,?,?,?,?,?,?)"""
        conn.executemany(sql, test_rows)
        conn.executemany(sql, future_rows)
        conn.commit()
    return len(test_rows), len(future_rows)


def main() -> None:
    args = parse_args()
    db_path = args.db.resolve()
    output_dir = args.output_dir.resolve()
    counts = require_database(db_path)
    print(f"Banco: {db_path}")
    print(
        "Volumes: "
        + ", ".join(f"{name}={total:,}" for name, total in counts.items())
    )
    if args.dry_run:
        print("Plano validado; nenhum modelo foi treinado e o banco nao foi alterado.")
        return

    np, pd, xgb = load_dependencies()
    print(f"Bibliotecas: pandas={pd.__version__}; xgboost={xgb.__version__}")
    with sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True) as conn:
        frames = {split: load_split(conn, pd, split) for split in VIEW_BY_SPLIT}

    ids = {name: frame[ID_COLUMNS].copy() for name, frame in frames.items()}
    y = {
        name: frame[TARGET].clip(lower=0).astype(float)
        for name, frame in frames.items()
        if name != "predicao"
    }
    features, usable_features = prepare_features(pd, frames)
    print(f"Features usadas: {len(usable_features)}")

    metrics: dict[str, Any] = {
        "executado_em": datetime.now().isoformat(timespec="seconds"),
        "banco": str(db_path),
        "alvo": "max(demanda_liquida, 0)",
        "linhas": counts,
        "features": usable_features,
        "validacao": {},
        "teste": {},
    }
    add_baselines(np, frames["validacao"], y["validacao"], metrics["validacao"])
    add_baselines(np, frames["teste"], y["teste"], metrics["teste"])

    models: dict[str, Any] = {}
    validation_predictions: dict[str, Any] = {}
    test_predictions: dict[str, Any] = {}
    future_predictions: dict[str, Any] = {}

    if args.model in {"both", "direct"}:
        print("Treinando XGBoost regressivo direto...")
        direct = train_direct(
            xgb,
            args,
            features["treino"],
            y["treino"],
            features["validacao"],
            y["validacao"],
        )
        models["direct"] = direct
        validation_predictions["direct"] = np.clip(direct.predict(features["validacao"]), 0, None)
        test_predictions["direct"] = np.clip(direct.predict(features["teste"]), 0, None)
        future_predictions["direct"] = np.clip(direct.predict(features["predicao"]), 0, None)

    if args.model in {"both", "two-stage"}:
        print("Treinando XGBoost em duas etapas...")
        classifier, amount = train_two_stage(
            np,
            xgb,
            args,
            features["treino"],
            y["treino"],
            features["validacao"],
            y["validacao"],
        )
        models["two_stage_classifier"] = classifier
        models["two_stage_amount"] = amount
        validation_predictions["two_stage"] = predict_two_stage(
            np, classifier, amount, features["validacao"]
        )
        test_predictions["two_stage"] = predict_two_stage(np, classifier, amount, features["teste"])
        future_predictions["two_stage"] = predict_two_stage(
            np, classifier, amount, features["predicao"]
        )

    for name, prediction in validation_predictions.items():
        metrics["validacao"][f"xgboost_{name}"] = metric_values(np, y["validacao"], prediction)
    for name, prediction in test_predictions.items():
        metrics["teste"][f"xgboost_{name}"] = metric_values(np, y["teste"], prediction)

    selected = min(
        validation_predictions,
        key=lambda name: metrics["validacao"][f"xgboost_{name}"]["wmape_percent"],
    )
    metrics["modelo_selecionado"] = selected
    print(f"Modelo selecionado pela validacao: {selected}")

    output_dir.mkdir(parents=True, exist_ok=True)
    for name, model in models.items():
        model.save_model(output_dir / f"{name}.json")
    importance_rows: list[dict[str, Any]] = []
    for name, model in models.items():
        importance_rows.extend(booster_importance(model, name))
    pd.DataFrame(importance_rows).to_csv(output_dir / "feature_importance.csv", index=False)
    save_json(output_dir / "metrics.json", metrics)

    if not args.no_write_predictions:
        test_total, future_total = write_predictions(
            db_path,
            ids["teste"],
            y["teste"].to_numpy(float),
            test_predictions[selected],
            ids["predicao"],
            future_predictions[selected],
            selected,
        )
        print(f"Previsoes gravadas: teste={test_total:,}; proxima semana={future_total:,}")

    print(f"Metricas: {output_dir / 'metrics.json'}")
    print(f"Modelos: {output_dir}")
    print("Treinamento concluido.")


if __name__ == "__main__":
    main()
