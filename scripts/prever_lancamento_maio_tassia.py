#!/usr/bin/env python3
"""Prevê a demanda da empresa para um novo lançamento do Maiô Tassia preto.

O script lê exclusivamente o SQLite do TCC. Ele junta as vendas semanais das
versões pretas já comercializadas do Maiô Tassia, testa o início da referência
232-6 como se fosse um lançamento novo e, então, ajusta o XGBoost com todo o
histórico disponível antes de prever as primeiras semanas do lançamento futuro.

O resultado representa vendas observadas condicionais a o produto estar
disponível para venda. Como o banco ainda não tem disponibilidade histórica
completa, o resultado não é uma ordem de produção nem estima demanda perdida.
"""

from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "tcc_demanda_15_09.db"
DEFAULT_OUTPUT = ROOT / "output" / "lancamento_maio_tassia"
PRODUTO_NOME = "MAIO TASSIA"
COR_NOME = "PRETO"
CODIGO_ERP_INFORMADO = "006986.001"

FEATURES = [
    "mes",
    "semana_iso",
    "idade_semanas",
    "demanda_lag_1",
    "demanda_lag_2",
    "demanda_lag_4",
    "media_movel_4",
    "preco_referencia",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument(
        "--lancamento",
        type=date.fromisoformat,
        default=date(2026, 10, 1),
        help="Data em que o novo lote estará disponível para venda (AAAA-MM-DD).",
    )
    parser.add_argument(
        "--preco-lancamento",
        type=float,
        required=True,
        help="Preço de venda planejado para a nova versão. Obrigatório para não inventar preço futuro.",
    )
    parser.add_argument("--horizonte-semanas", type=int, default=4)
    parser.add_argument(
        "--referencia-validacao",
        default="232-6",
        help="Referência histórica usada como lançamento independente de validação.",
    )
    parser.add_argument("--n-estimators", type=int, default=250)
    parser.add_argument("--max-depth", type=int, default=3)
    parser.add_argument("--learning-rate", type=float, default=0.05)
    parser.add_argument("--random-state", type=int, default=42)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error(f"Banco inexistente: {args.db}")
    if args.preco_lancamento <= 0:
        parser.error("--preco-lancamento deve ser maior que zero")
    if not 1 <= args.horizonte_semanas <= 12:
        parser.error("--horizonte-semanas deve estar entre 1 e 12")
    if args.n_estimators < 1 or args.max_depth < 1 or args.learning_rate <= 0:
        parser.error("Parâmetros do XGBoost inválidos")
    return args


def monday(value: date) -> date:
    return value - timedelta(days=value.weekday())


def sunday_before(value: date) -> date:
    """Descarta a semana ainda em andamento no corte de dados."""
    return monday(value) - timedelta(days=1)


def query_weekly_sales(conn: sqlite3.Connection) -> tuple[list[dict], date]:
    """Obtém somente as coortes pretas do Maiô Tassia com venda efetiva."""
    cutoff_row = conn.execute(
        """
        SELECT MAX(t.data)
        FROM fato_venda_item v
        JOIN dim_tempo t ON t.tempo_sk = v.tempo_sk
        """
    ).fetchone()
    if not cutoff_row or not cutoff_row[0]:
        raise ValueError("Não há vendas no banco")
    cutoff = date.fromisoformat(cutoff_row[0])
    last_complete = sunday_before(cutoff)

    rows = conn.execute(
        """
        SELECT
            p.produto_sk,
            p.produto_apelido AS referencia,
            p.colecao_nome,
            date(t.data, '-' || ((CAST(strftime('%w', t.data) AS INTEGER) + 6) % 7) || ' days') AS semana_inicio,
            SUM(v.quantidade_vendida) AS demanda,
            CASE WHEN SUM(v.quantidade_vendida) > 0
                THEN SUM(v.quantidade_vendida * v.preco_unitario) / SUM(v.quantidade_vendida)
            END AS preco_medio_semana
        FROM fato_venda_item v
        JOIN dim_tempo t ON t.tempo_sk = v.tempo_sk
        JOIN dim_produto p ON p.produto_sk = v.produto_sk
        WHERE upper(p.produto_nome) = ?
          AND upper(p.cor_nome) = ?
          AND v.quantidade_vendida > 0
          AND date(t.data) <= ?
        GROUP BY p.produto_sk, p.produto_apelido, p.colecao_nome, semana_inicio
        ORDER BY p.produto_sk, semana_inicio
        """,
        (PRODUTO_NOME, COR_NOME, last_complete.isoformat()),
    ).fetchall()
    if not rows:
        raise ValueError("Não foram encontradas vendas do Maiô Tassia preto antes do corte")
    return [dict(row) for row in rows], last_complete


def build_dataset(weekly_rows: list[dict], last_complete: date):
    """Cria semanas entre primeira venda e corte, mantendo zeros intermediários.

    Não acrescenta semanas depois da última venda como zeros: sem saldo histórico
    completo, isso confundiria falta de estoque com ausência de demanda.
    """
    import pandas as pd

    grouped: dict[tuple[int, str, str], dict[date, dict]] = {}
    for row in weekly_rows:
        key = (int(row["produto_sk"]), row["referencia"], row["colecao_nome"])
        grouped.setdefault(key, {})[date.fromisoformat(row["semana_inicio"])] = row

    records: list[dict] = []
    for (produto_sk, referencia, colecao), sales in grouped.items():
        first_week = min(sales)
        last_sale_week = min(max(sales), last_complete)
        history: list[float] = []
        last_price: float | None = None
        current = first_week
        while current <= last_sale_week:
            row = sales.get(current)
            demand = float(row["demanda"]) if row else 0.0
            if row and row["preco_medio_semana"] is not None:
                last_price = float(row["preco_medio_semana"])
            if last_price is None:
                raise ValueError(f"Preço ausente na primeira semana da coorte {referencia}")
            records.append(
                {
                    "produto_sk": produto_sk,
                    "referencia": referencia,
                    "colecao": colecao,
                    "periodo": current.isoformat(),
                    "mes": current.month,
                    "semana_iso": int(current.isocalendar().week),
                    "idade_semanas": len(history),
                    "demanda_lag_1": history[-1] if len(history) >= 1 else 0.0,
                    "demanda_lag_2": history[-2] if len(history) >= 2 else 0.0,
                    "demanda_lag_4": history[-4] if len(history) >= 4 else 0.0,
                    "media_movel_4": sum(history[-4:]) / min(4, len(history)) if history else 0.0,
                    "preco_referencia": last_price,
                    "demanda_observada": demand,
                }
            )
            history.append(demand)
            current += timedelta(days=7)
    frame = pd.DataFrame.from_records(records)
    if frame.empty:
        raise ValueError("Não foi possível criar a série semanal")
    return frame


def make_model(args: argparse.Namespace):
    import xgboost as xgb

    return xgb.XGBRegressor(
        objective="reg:squarederror",
        eval_metric="mae",
        n_estimators=args.n_estimators,
        max_depth=args.max_depth,
        learning_rate=args.learning_rate,
        min_child_weight=3,
        subsample=0.85,
        colsample_bytree=0.9,
        reg_alpha=0.1,
        reg_lambda=1.0,
        tree_method="hist",
        n_jobs=4,
        random_state=args.random_state,
    )


def validate_launch(frame, args: argparse.Namespace) -> dict:
    """Valida a primeira janela da 232-6 sem usar dados posteriores a ela."""
    import numpy as np

    validation = frame[frame["referencia"] == args.referencia_validacao].sort_values("periodo")
    if len(validation) < args.horizonte_semanas:
        return {"status": "NAO_EXECUTADA", "motivo": "Coorte de validação com semanas insuficientes"}
    first_period = validation.iloc[0]["periodo"]
    train = frame[(frame["referencia"] != args.referencia_validacao) & (frame["periodo"] < first_period)]
    test = validation.head(args.horizonte_semanas)
    if len(train) < 30:
        return {"status": "NAO_EXECUTADA", "motivo": "Histórico anterior insuficiente para validação"}
    model = make_model(args)
    model.fit(train[FEATURES], train["demanda_observada"])
    predicted = np.clip(model.predict(test[FEATURES]), 0, None)
    observed = test["demanda_observada"].to_numpy(float)
    return {
        "status": "EXECUTADA",
        "referencia": args.referencia_validacao,
        "inicio": first_period,
        "semanas": int(len(test)),
        "mae": float(np.mean(np.abs(predicted - observed))),
        "wmape_percent": float(100 * np.abs(predicted - observed).sum() / observed.sum()) if observed.sum() else None,
        "observado_total": float(observed.sum()),
        "previsto_total": float(predicted.sum()),
    }


def forecast_launch(frame, args: argparse.Namespace):
    import numpy as np
    import pandas as pd

    model = make_model(args)
    model.fit(frame[FEATURES], frame["demanda_observada"])
    launch_week = monday(args.lancamento)
    history: list[float] = []
    predictions: list[dict] = []
    for age in range(args.horizonte_semanas):
        current = launch_week + timedelta(days=7 * age)
        feature = {
            "mes": current.month,
            "semana_iso": int(current.isocalendar().week),
            "idade_semanas": age,
            "demanda_lag_1": history[-1] if len(history) >= 1 else 0.0,
            "demanda_lag_2": history[-2] if len(history) >= 2 else 0.0,
            "demanda_lag_4": history[-4] if len(history) >= 4 else 0.0,
            "media_movel_4": sum(history[-4:]) / min(4, len(history)) if history else 0.0,
            "preco_referencia": args.preco_lancamento,
        }
        predicted = float(np.clip(model.predict(pd.DataFrame([feature])[FEATURES])[0], 0, None))
        predictions.append(
            {
                "periodo_inicio": current.isoformat(),
                "idade_semanas": age,
                "previsao_demanda": predicted,
                "previsao_demanda_arredondada": int(round(predicted)),
                "preco_lancamento": args.preco_lancamento,
            }
        )
        history.append(predicted)
    return pd.DataFrame.from_records(predictions), model


def save_result(output: Path, history, forecast, metadata: dict) -> None:
    output.mkdir(parents=True, exist_ok=False)
    with sqlite3.connect(output / "resultado_maio_tassia.db") as conn:
        history.to_sql("historico_semanal_treino", conn, index=False, if_exists="replace")
        forecast.to_sql("previsao_lancamento", conn, index=False, if_exists="replace")
        conn.execute("CREATE TABLE metadados (chave TEXT PRIMARY KEY, valor TEXT NOT NULL)")
        conn.executemany(
            "INSERT INTO metadados VALUES (?, ?)",
            [(key, json.dumps(value, ensure_ascii=False)) for key, value in metadata.items()],
        )
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Falha na integridade da saída: {integrity}")
    (output / "resumo.json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    args = parse_args()
    try:
        import numpy  # noqa: F401
        import pandas  # noqa: F401
        import xgboost  # noqa: F401
    except ModuleNotFoundError as exc:
        raise SystemExit(f"Dependência ausente: {exc.name}. Instale pandas, numpy e xgboost.") from exc

    with sqlite3.connect(f"file:{args.db.resolve().as_posix()}?mode=ro", uri=True) as conn:
        conn.row_factory = sqlite3.Row
        weekly_rows, last_complete = query_weekly_sales(conn)
    history = build_dataset(weekly_rows, last_complete)
    validation = validate_launch(history, args)
    forecast, _ = forecast_launch(history, args)
    output = args.output_root / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    metadata = {
        "produto": "Maiô Tassia",
        "cor": COR_NOME.title(),
        "codigo_erp_informado": CODIGO_ERP_INFORMADO,
        "referencia_alvo": "232-6",
        "fonte_sqlite": str(args.db.resolve()),
        "corte_ultima_semana_completa": last_complete.isoformat(),
        "lancamento_simulado": args.lancamento.isoformat(),
        "primeira_semana_simulada": monday(args.lancamento).isoformat(),
        "horizonte_semanas": args.horizonte_semanas,
        "preco_lancamento_informado": args.preco_lancamento,
        "linhas_treino": int(len(history)),
        "coortes": history[["produto_sk", "referencia", "colecao"]].drop_duplicates().to_dict("records"),
        "validacao_lancamento": validation,
        "demanda_total_prevista": float(forecast["previsao_demanda"].sum()),
        "aviso": (
            "Previsão de vendas observadas condicionais à disponibilidade. Não usar como ordem de produção: "
            "não há estoque histórico completo nem dados futuros de preço, campanha ou distribuição."
        ),
    }
    save_result(output, history, forecast, metadata)
    print(f"Resultado: {output}")
    print(f"Demanda prevista ({args.horizonte_semanas} semanas): {metadata['demanda_total_prevista']:.2f} peças")
    print("Validação:", validation["status"], "MAE:", validation.get("mae"))


if __name__ == "__main__":
    main()
