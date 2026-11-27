#!/usr/bin/env python3
"""Migra o banco existente para a regra da filial 1 (fabrica)."""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from build_local_db import (
    DEFAULT_DB,
    apply_factory_operation_rules,
    create_views,
)


REDUNDANT_COLUMNS = ("venda_efetiva", "devolucao", "remessa", "transferencia")


def column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}


def backup_database(db_path: Path, backup_path: Path) -> None:
    if backup_path.exists():
        return
    with sqlite3.connect(db_path) as source, sqlite3.connect(backup_path) as target:
        source.backup(target)


def migrate(db_path: Path) -> Path:
    backup_path = db_path.with_name(f"{db_path.stem}.antes_regra_fabrica.bak")
    backup_database(db_path, backup_path)

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.executescript(
            """
            DROP VIEW IF EXISTS vw_movimento_item_tamanho;
            DROP VIEW IF EXISTS vw_venda_classificada;
            DROP VIEW IF EXISTS vw_venda_efetiva;
            DROP VIEW IF EXISTS vw_demanda_empresa_periodo;
            DROP VIEW IF EXISTS vw_estoque_empresa_periodo;
            DROP VIEW IF EXISTS vw_ml_base;
            DROP VIEW IF EXISTS vw_ml_treino_h1;
            DROP VIEW IF EXISTS vw_ml_predicao;
            DROP VIEW IF EXISTS vw_ml_auditoria;
            """
        )
        for table in ("cfg_operacao_demanda", "dim_operacao"):
            existing = column_names(conn, table)
            for column in REDUNDANT_COLUMNS:
                if column in existing:
                    conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")

        apply_factory_operation_rules(conn)
        conn.execute(
            """
            UPDATE dim_operacao
            SET classificacao = (
                    SELECT c.classificacao FROM cfg_operacao_demanda c
                    WHERE c.empresa_codigo = dim_operacao.empresa_codigo
                      AND c.filial_codigo = dim_operacao.filial_codigo
                      AND c.operacao_codigo = dim_operacao.operacao_codigo
                ),
                afeta_estoque = (
                    SELECT c.afeta_estoque FROM cfg_operacao_demanda c
                    WHERE c.empresa_codigo = dim_operacao.empresa_codigo
                      AND c.filial_codigo = dim_operacao.filial_codigo
                      AND c.operacao_codigo = dim_operacao.operacao_codigo
                ),
                sinal_estoque = (
                    SELECT c.sinal_estoque FROM cfg_operacao_demanda c
                    WHERE c.empresa_codigo = dim_operacao.empresa_codigo
                      AND c.filial_codigo = dim_operacao.filial_codigo
                      AND c.operacao_codigo = dim_operacao.operacao_codigo
                ),
                sinal_demanda = (
                    SELECT c.sinal_demanda FROM cfg_operacao_demanda c
                    WHERE c.empresa_codigo = dim_operacao.empresa_codigo
                      AND c.filial_codigo = dim_operacao.filial_codigo
                      AND c.operacao_codigo = dim_operacao.operacao_codigo
                )
            """
        )
        create_views(conn)
        conn.execute("PRAGMA optimize")
        conn.commit()

    return backup_path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    database = args.db.resolve()
    backup = migrate(database)
    print(f"[ok] Banco atualizado: {database}")
    print(f"[ok] Backup anterior: {backup}")
