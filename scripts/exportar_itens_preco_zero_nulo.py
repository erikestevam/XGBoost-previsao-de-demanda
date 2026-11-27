import argparse
import csv
import json
import sqlite3
from pathlib import Path


PREDICATE = "mi.MOI_PRU IS NULL OR CAST(mi.MOI_PRU AS REAL) = 0"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--csv", type=Path, required=True)
    parser.add_argument("--metadata", type=Path, required=True)
    args = parser.parse_args()

    args.csv.parent.mkdir(parents=True, exist_ok=True)
    args.metadata.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(
        f"file:{args.database.resolve().as_posix()}?mode=ro", uri=True
    )
    try:
        cursor = connection.cursor()
        query = f"""
            SELECT
                CASE WHEN mi.MOI_PRU IS NULL THEN 'Nulo' ELSE 'Zero' END AS motivo_preco,
                mi.MOI_COD,
                mi.MOI_MOV,
                mi.MOI_EMP,
                mi.MOI_FIL,
                mi.MOI_LCD,
                mi.MOI_DTE,
                m.MOV_DTE,
                m.MOV_OPC,
                m.MOV_SIT,
                mi.MOI_SIT,
                mi.MOI_PRO,
                p.PRO_NOM,
                p.PRO_MDL,
                p.PRO_CLO,
                p.PRO_COR,
                mi.MOI_GRD,
                mi.MOI_QTD,
                mi.MOI_PRU,
                mi.MOI_CUS,
                mi.MOI_DES,
                mi.MOI_VLQ,
                mi.MOI_ORI
            FROM raw_movimentoitens AS mi
            LEFT JOIN raw_movimento AS m
              ON m.MOV_EMP = mi.MOI_EMP AND m.MOV_COD = mi.MOI_MOV
            LEFT JOIN raw_produto AS p
              ON p.PRO_EMP = mi.MOI_EMP AND p.PRO_COD = mi.MOI_PRO
            WHERE {PREDICATE}
            ORDER BY mi.MOI_FIL, mi.MOI_DTE, mi.MOI_MOV, mi.MOI_COD
        """
        headers = [
            "Motivo do preço", "Código do item", "Movimento", "Empresa", "Filial",
            "Local de depósito", "Data do item", "Data do movimento", "Operação",
            "Situação do movimento", "Situação do item", "Código do produto", "Produto",
            "Modelo", "Coleção", "Cor", "Grade", "Quantidade total", "Preço unitário",
            "Custo unitário", "Desconto", "Valor líquido", "Origem do item",
        ]

        row_count = 0
        with args.csv.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(headers)
            for row in cursor.execute(query):
                writer.writerow(row)
                row_count += 1

        summary_query = f"""
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN mi.MOI_PRU IS NULL THEN 1 ELSE 0 END) AS nulos,
                SUM(CASE WHEN mi.MOI_PRU IS NOT NULL THEN 1 ELSE 0 END) AS zeros,
                COUNT(DISTINCT mi.MOI_MOV) AS movimentos,
                COUNT(DISTINCT mi.MOI_PRO) AS produtos,
                MIN(mi.MOI_DTE) AS data_min,
                MAX(mi.MOI_DTE) AS data_max,
                COALESCE(SUM(mi.MOI_QTD), 0) AS quantidade_total
            FROM raw_movimentoitens AS mi
            WHERE {PREDICATE}
        """
        summary = cursor.execute(summary_query).fetchone()
        branches = cursor.execute(
            f"""
            SELECT mi.MOI_FIL, COUNT(*)
            FROM raw_movimentoitens AS mi
            WHERE {PREDICATE}
            GROUP BY mi.MOI_FIL
            ORDER BY mi.MOI_FIL
            """
        ).fetchall()

        metadata = {
            "source": str(args.database.resolve()),
            "predicate": "MOI_PRU IS NULL OR CAST(MOI_PRU AS REAL) = 0",
            "rowCount": row_count,
            "nullCount": summary[1],
            "zeroCount": summary[2],
            "distinctMovements": summary[3],
            "distinctProducts": summary[4],
            "dateMin": summary[5],
            "dateMax": summary[6],
            "quantityTotal": summary[7],
            "branches": [{"branch": branch, "count": count} for branch, count in branches],
        }
        args.metadata.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    finally:
        connection.close()


if __name__ == "__main__":
    main()
