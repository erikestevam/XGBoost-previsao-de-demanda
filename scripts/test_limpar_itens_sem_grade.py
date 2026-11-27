import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
from limpar_itens_sem_grade import (  # noqa: E402
    clean_copy,
    inspect_candidates,
    validate_candidates,
)


class LimparItensSemGradeTest(unittest.TestCase):
    def create_database(self, path: Path, referenced: bool = False, unexpected_branch: bool = False) -> None:
        with closing(sqlite3.connect(path)) as connection:
            connection.executescript(
                """
                CREATE TABLE raw_movimentoitens (
                    MOI_COD INTEGER,
                    MOI_MOV INTEGER,
                    MOI_EMP INTEGER,
                    MOI_FIL INTEGER,
                    MOI_PRO INTEGER,
                    MOI_DTE TEXT,
                    MOI_GRD TEXT,
                    MOI_QTD REAL
                );
                CREATE TABLE raw_movimento (MOV_COD INTEGER, MOV_EMP INTEGER, MOV_OPC INTEGER);
                CREATE TABLE raw_produto (PRO_COD INTEGER, PRO_EMP INTEGER, PRO_NOM TEXT);
                CREATE TABLE fato_venda_item (
                    movimento_codigo INTEGER,
                    movimento_item_codigo INTEGER
                );
                INSERT INTO raw_movimento VALUES (10,1,15),(11,1,5),(12,1,15);
                INSERT INTO raw_produto VALUES (100,1,'TECIDO'),(101,1,'CAMISETA');
                INSERT INTO raw_movimentoitens VALUES
                    (1,10,1,1,100,'2026-01-01',NULL,5),
                    (2,10,1,1,100,'2026-01-01','',3),
                    (3,11,1,2,101,'2026-01-02','7',1);
                """
            )
            if unexpected_branch:
                connection.execute(
                    "INSERT INTO raw_movimentoitens VALUES (4,12,1,2,100,'2026-01-03',NULL,2)"
                )
            if referenced:
                connection.execute("INSERT INTO fato_venda_item VALUES (10,1)")
            connection.commit()

    def test_clean_copy_removes_only_missing_grade_and_preserves_source(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "source.db"
            output = Path(temp_dir) / "clean.db"
            self.create_database(source)

            with closing(sqlite3.connect(source)) as connection:
                report = inspect_candidates(connection)
            validate_candidates(report, (1,))
            result = clean_copy(source, output, run_vacuum=False)

            self.assertEqual(result["itens_removidos"], 2)
            with closing(sqlite3.connect(source)) as connection:
                self.assertEqual(connection.execute("SELECT COUNT(*) FROM raw_movimentoitens").fetchone()[0], 3)
            with closing(sqlite3.connect(output)) as connection:
                rows = connection.execute(
                    "SELECT MOI_COD,MOI_GRD FROM raw_movimentoitens ORDER BY MOI_COD"
                ).fetchall()
                self.assertEqual(rows, [(3, "7")])

    def test_blocks_items_referenced_by_fact(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "source.db"
            self.create_database(source, referenced=True)
            with closing(sqlite3.connect(source)) as connection:
                report = inspect_candidates(connection)
            with self.assertRaisesRegex(RuntimeError, "referenciados"):
                validate_candidates(report, (1,))

    def test_blocks_unexpected_branch(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source = Path(temp_dir) / "source.db"
            self.create_database(source, unexpected_branch=True)
            with closing(sqlite3.connect(source)) as connection:
                report = inspect_candidates(connection)
            with self.assertRaisesRegex(RuntimeError, "Filiais inesperadas"):
                validate_candidates(report, (1,))


if __name__ == "__main__":
    unittest.main()
