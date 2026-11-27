"""Remove materiais sem grade de uma copia auditavel do banco SQLite.

O banco de origem nunca e alterado. O modo padrao apenas mostra o plano; a
criacao da copia limpa exige ``--aplicar``. A remocao e limitada a itens com
``MOI_GRD`` nulo ou vazio e, por seguranca, somente as filiais explicitamente
permitidas podem aparecer no conjunto.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from collections.abc import Iterable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "tcc_demanda_15_09.db"
DEFAULT_OUTPUT = ROOT / "database" / "tcc_demanda_15_09_sem_materiais.db"
MISSING_GRADE_FILTER = "MOI_GRD IS NULL OR TRIM(CAST(MOI_GRD AS TEXT)) = ''"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_branches(value: str) -> tuple[int, ...]:
    try:
        branches = tuple(sorted({int(item.strip()) for item in value.split(",") if item.strip()}))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "--filiais-permitidas aceita apenas inteiros separados por virgula"
        ) from exc
    if not branches:
        raise argparse.ArgumentTypeError("Informe ao menos uma filial permitida")
    return branches


def object_exists(connection: sqlite3.Connection, name: str, object_type: str = "table") -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type=? AND name=?", (object_type, name)
        ).fetchone()
        is not None
    )


def table_columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}


def validate_schema(connection: sqlite3.Connection) -> None:
    if not object_exists(connection, "raw_movimentoitens"):
        raise RuntimeError("Tabela obrigatoria ausente: raw_movimentoitens")
    required = {"MOI_COD", "MOI_MOV", "MOI_EMP", "MOI_FIL", "MOI_PRO", "MOI_DTE", "MOI_GRD"}
    missing = required - table_columns(connection, "raw_movimentoitens")
    if missing:
        raise RuntimeError(
            "Colunas obrigatorias ausentes em raw_movimentoitens: " + ", ".join(sorted(missing))
        )


def scalar(connection: sqlite3.Connection, sql: str, parameters: Iterable[object] = ()) -> object:
    row = connection.execute(sql, tuple(parameters)).fetchone()
    return row[0] if row else None


def inspect_candidates(connection: sqlite3.Connection) -> dict[str, object]:
    validate_schema(connection)
    total, movements, products, first_date, last_date, quantity = connection.execute(
        f"""
        SELECT COUNT(*), COUNT(DISTINCT MOI_MOV), COUNT(DISTINCT MOI_PRO),
               MIN(substr(MOI_DTE,1,10)), MAX(substr(MOI_DTE,1,10)),
               SUM(COALESCE(MOI_QTD,0))
        FROM raw_movimentoitens
        WHERE {MISSING_GRADE_FILTER}
        """
    ).fetchone()

    by_branch = [
        {"filial": row[0], "itens": row[1]}
        for row in connection.execute(
            f"""
            SELECT MOI_FIL, COUNT(*)
            FROM raw_movimentoitens
            WHERE {MISSING_GRADE_FILTER}
            GROUP BY MOI_FIL
            ORDER BY MOI_FIL
            """
        )
    ]

    by_operation: list[dict[str, object]] = []
    if object_exists(connection, "raw_movimento"):
        by_operation = [
            {"operacao": row[0], "itens": row[1]}
            for row in connection.execute(
                f"""
                SELECT m.MOV_OPC, COUNT(*)
                FROM raw_movimentoitens AS i
                LEFT JOIN raw_movimento AS m
                  ON m.MOV_EMP=i.MOI_EMP AND m.MOV_COD=i.MOI_MOV
                WHERE {MISSING_GRADE_FILTER.replace('MOI_', 'i.MOI_')}
                GROUP BY m.MOV_OPC
                ORDER BY COUNT(*) DESC, m.MOV_OPC
                """
            )
        ]

    top_products: list[dict[str, object]] = []
    if object_exists(connection, "raw_produto"):
        top_products = [
            {"produto": row[0], "descricao": row[1], "itens": row[2]}
            for row in connection.execute(
                f"""
                SELECT i.MOI_PRO, p.PRO_NOM, COUNT(*)
                FROM raw_movimentoitens AS i
                LEFT JOIN raw_produto AS p
                  ON p.PRO_EMP=i.MOI_EMP AND p.PRO_COD=i.MOI_PRO
                WHERE {MISSING_GRADE_FILTER.replace('MOI_', 'i.MOI_')}
                GROUP BY i.MOI_PRO, p.PRO_NOM
                ORDER BY COUNT(*) DESC, i.MOI_PRO
                LIMIT 25
                """
            )
        ]

    referenced = 0
    if object_exists(connection, "fato_venda_item"):
        fact_columns = table_columns(connection, "fato_venda_item")
        if {"movimento_codigo", "movimento_item_codigo"} <= fact_columns:
            referenced = int(
                scalar(
                    connection,
                    f"""
                    SELECT COUNT(*)
                    FROM raw_movimentoitens AS i
                    WHERE ({MISSING_GRADE_FILTER.replace('MOI_', 'i.MOI_')})
                      AND EXISTS (
                          SELECT 1
                          FROM fato_venda_item AS f
                          WHERE f.movimento_codigo=i.MOI_MOV
                            AND f.movimento_item_codigo=i.MOI_COD
                      )
                    """,
                )
                or 0
            )

    return {
        "itens": int(total or 0),
        "movimentos": int(movements or 0),
        "produtos": int(products or 0),
        "quantidade_total": float(quantity or 0),
        "primeira_data": first_date,
        "ultima_data": last_date,
        "por_filial": by_branch,
        "por_operacao": by_operation,
        "principais_produtos": top_products,
        "itens_referenciados_em_fato_venda_item": referenced,
    }


def validate_candidates(report: dict[str, object], allowed_branches: tuple[int, ...]) -> None:
    unexpected = sorted(
        -1 if row["filial"] is None else int(row["filial"])
        for row in report["por_filial"]  # type: ignore[index]
        if row["filial"] is None or int(row["filial"]) not in allowed_branches
    )
    if unexpected:
        raise RuntimeError(
            "Filiais inesperadas entre os itens sem grade: "
            + ", ".join(map(str, unexpected))
            + ". Revise os dados ou ajuste --filiais-permitidas conscientemente."
        )
    if report["itens_referenciados_em_fato_venda_item"]:
        raise RuntimeError(
            "A limpeza foi bloqueada: ha itens sem grade referenciados em fato_venda_item. "
            "Recrie e reconcilie a camada analitica antes de removê-los."
        )


def copy_database(source_path: Path, destination_path: Path) -> None:
    with closing(sqlite3.connect(f"file:{source_path.as_posix()}?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(destination_path)) as destination:
            source.backup(destination)


def count_orphan_movements(connection: sqlite3.Connection) -> int | None:
    if not object_exists(connection, "raw_movimento"):
        return None
    return int(
        scalar(
            connection,
            """
            SELECT COUNT(*)
            FROM raw_movimento AS m
            WHERE NOT EXISTS (
                SELECT 1 FROM raw_movimentoitens AS i
                WHERE i.MOI_EMP=m.MOV_EMP AND i.MOI_MOV=m.MOV_COD
            )
            """,
        )
        or 0
    )


def clean_copy(source_path: Path, output_path: Path, run_vacuum: bool = True) -> dict[str, object]:
    if output_path.exists():
        raise FileExistsError(
            f"A saida ja existe: {output_path}. Escolha outro --saida ou remova-a conscientemente."
        )
    if source_path.resolve() == output_path.resolve():
        raise RuntimeError("A saida deve ser diferente do banco de origem")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{output_path.stem}.", suffix=".tmp.db", dir=output_path.parent
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        copy_database(source_path, temp_path)
        with closing(sqlite3.connect(temp_path, timeout=60)) as connection:
            connection.execute("PRAGMA foreign_keys=ON")
            before = int(scalar(connection, "SELECT COUNT(*) FROM raw_movimentoitens") or 0)
            orphan_before = count_orphan_movements(connection)
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                f"DELETE FROM raw_movimentoitens WHERE {MISSING_GRADE_FILTER}"
            )
            removed = cursor.rowcount
            connection.commit()
            remaining_candidates = int(
                scalar(
                    connection,
                    f"SELECT COUNT(*) FROM raw_movimentoitens WHERE {MISSING_GRADE_FILTER}",
                )
                or 0
            )
            after = int(scalar(connection, "SELECT COUNT(*) FROM raw_movimentoitens") or 0)
            orphan_after = count_orphan_movements(connection)
            integrity = scalar(connection, "PRAGMA integrity_check")
            if remaining_candidates != 0 or before - after != removed:
                raise RuntimeError("A reconciliacao da remocao falhou; a saida temporaria sera descartada")
            if integrity != "ok":
                raise RuntimeError(f"Falha de integridade SQLite apos a limpeza: {integrity}")
            connection.execute("PRAGMA journal_mode=DELETE")
            if run_vacuum:
                connection.execute("VACUUM")
            connection.execute("PRAGMA optimize")

        os.replace(temp_path, output_path)
        return {
            "itens_antes": before,
            "itens_removidos": removed,
            "itens_depois": after,
            "candidatos_restantes": remaining_candidates,
            "movimentos_sem_itens_antes": orphan_before,
            "movimentos_sem_itens_depois": orphan_after,
            "integridade": integrity,
            "vacuum_executado": run_vacuum,
        }
    finally:
        temp_path.unlink(missing_ok=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Remove itens sem grade de uma copia do SQLite, preservando a origem."
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="Banco SQLite de origem")
    parser.add_argument(
        "--saida", type=Path, default=DEFAULT_OUTPUT, help="Nova copia SQLite sem os materiais"
    )
    parser.add_argument(
        "--filiais-permitidas",
        type=parse_branches,
        default=(1,),
        help="Filiais que podem conter os itens removidos; padrao: 1",
    )
    parser.add_argument(
        "--aplicar",
        action="store_true",
        help="Cria a copia limpa; sem esta opcao o script apenas mostra o plano",
    )
    parser.add_argument(
        "--sem-vacuum", action="store_true", help="Nao compacta a copia apos a remocao"
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    source_path = args.db.resolve()
    output_path = args.saida.resolve()
    if not source_path.is_file():
        raise SystemExit(f"Banco de origem inexistente: {source_path}")

    source_hash_before = file_sha256(source_path)
    with closing(
        sqlite3.connect(f"file:{source_path.as_posix()}?mode=ro", uri=True)
    ) as connection:
        report = inspect_candidates(connection)
    validate_candidates(report, args.filiais_permitidas)

    print(f"Banco de origem: {source_path}")
    print(f"Saida planejada: {output_path}")
    print(f"Itens sem grade: {report['itens']:,}")
    print(f"Movimentos: {report['movimentos']:,}; produtos: {report['produtos']:,}")
    print(f"Periodo: {report['primeira_data']} a {report['ultima_data']}")
    print("Por filial: " + ", ".join(f"{row['filial']}={row['itens']:,}" for row in report["por_filial"]))
    if not args.aplicar:
        print("Plano concluido; nenhum arquivo foi criado ou alterado. Use --aplicar para gerar a copia limpa.")
        return

    result = clean_copy(source_path, output_path, run_vacuum=not args.sem_vacuum)
    source_hash_after = file_sha256(source_path)
    if source_hash_before != source_hash_after:
        output_path.unlink(missing_ok=True)
        raise RuntimeError("O banco de origem mudou durante a operacao; a copia limpa foi descartada")

    audit = {
        "executado_em_utc": datetime.now(timezone.utc).isoformat(),
        "origem": str(source_path),
        "origem_sha256": source_hash_before,
        "saida": str(output_path),
        "filtro": MISSING_GRADE_FILTER,
        "filiais_permitidas": list(args.filiais_permitidas),
        "plano": report,
        "resultado": result,
    }
    audit_path = output_path.with_suffix(output_path.suffix + ".auditoria.json")
    audit_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[ok] Copia limpa criada: {output_path}")
    print(f"[ok] Itens removidos: {result['itens_removidos']:,}")
    print(f"[ok] Integridade SQLite: {result['integridade']}")
    print(f"[ok] Auditoria: {audit_path}")
    print("[ok] O banco de origem foi preservado.")


if __name__ == "__main__":
    main()
