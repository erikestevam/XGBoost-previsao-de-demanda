import sqlite3
from pathlib import Path


DB_PATH = Path("database/tcc_demanda_15_09.db")
PREDICATE = "MOI_PRU IS NULL OR CAST(MOI_PRU AS REAL) = 0"


def main() -> None:
    connection = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)
    try:
        cursor = connection.cursor()
        total = cursor.execute(
            f"SELECT COUNT(*) FROM raw_movimentoitens WHERE {PREDICATE}"
        ).fetchone()[0]
        types = cursor.execute(
            f"""
            SELECT CASE WHEN MOI_PRU IS NULL THEN 'NULO' ELSE 'ZERO' END, COUNT(*)
            FROM raw_movimentoitens
            WHERE {PREDICATE}
            GROUP BY 1
            ORDER BY 1
            """
        ).fetchall()
        branches = cursor.execute(
            f"""
            SELECT MOI_FIL, COUNT(*)
            FROM raw_movimentoitens
            WHERE {PREDICATE}
            GROUP BY MOI_FIL
            ORDER BY MOI_FIL
            """
        ).fetchall()

        print(f"TOTAL\t{total}")
        for price_type, count in types:
            print(f"TIPO\t{price_type}\t{count}")
        for branch, count in branches:
            print(f"FILIAL\t{branch}\t{count}")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
