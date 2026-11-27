#!/usr/bin/env python3
"""Ingestao da base Dados25-10 para SQLite, com complementacao transparente de Dados24-09."""

from __future__ import annotations

import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "scripts"))

from cleanup_sql_exports import KEEP_TABLES, human_size
from prepare_sql_exports_for_sqlite import (
    create_raw_indexes,
    detect_encoding,
    import_table,
    quote_identifier,
)

PRIMARY_SOURCE = ROOT / "Dados25-10"
FALLBACK_SOURCE = ROOT / "Dados24-09"
TARGET_DB = ROOT / "database" / "tcc_demanda_25_10.db"


def main() -> None:
    t0 = time.time()
    print(f"=== Ingestao da Base 25/10/2026 para SQLite ===")
    print(f"Origem Primaria: {PRIMARY_SOURCE}")
    print(f"Origem Complementar: {FALLBACK_SOURCE}")
    print(f"Destino: {TARGET_DB}")

    if not PRIMARY_SOURCE.is_dir():
        raise SystemExit(f"Diretorio primario inexistente: {PRIMARY_SOURCE}")
    if not FALLBACK_SOURCE.is_dir():
        raise SystemExit(f"Diretorio complementar inexistente: {FALLBACK_SOURCE}")

    tables_plan: list[tuple[str, Path, str]] = []
    for table in sorted(KEEP_TABLES):
        primary_file = PRIMARY_SOURCE / f"{table}.sql"
        fallback_file = FALLBACK_SOURCE / f"{table}.sql"
        if primary_file.is_file() and primary_file.stat().st_size > 0:
            tables_plan.append((table, primary_file, "Dados25-10"))
        elif fallback_file.is_file() and fallback_file.stat().st_size > 0:
            tables_plan.append((table, fallback_file, "Dados24-09 (complementar)"))

    print(f"\nTabelas selecionadas para carga: {len(tables_plan)}")
    for table, path, origin in tables_plan:
        print(f"  - {table:<28} {human_size(path.stat().st_size):>10} [{origin}]")

    total_bytes = sum(p.stat().st_size for _, p, _ in tables_plan)
    print(f"\nVolume total a processar: {human_size(total_bytes)}")

    TARGET_DB.parent.mkdir(parents=True, exist_ok=True)
    if TARGET_DB.exists():
        print(f"Removendo versao anterior de {TARGET_DB}...")
        TARGET_DB.unlink()
        for suffix in ("-wal", "-shm"):
            s = Path(str(TARGET_DB) + suffix)
            if s.exists():
                s.unlink()

    with sqlite3.connect(TARGET_DB) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS _import_manifest (
                   tabela TEXT PRIMARY KEY,
                   arquivo TEXT NOT NULL,
                   bytes INTEGER NOT NULL,
                   registros INTEGER NOT NULL,
                   importado_em TEXT NOT NULL,
                   origem TEXT NOT NULL
               )"""
        )

        total_records = 0
        for table, path, origin in tables_plan:
            step_t0 = time.time()
            records = import_table(conn, path, batch_size=10_000)
            conn.execute(
                """INSERT OR REPLACE INTO _import_manifest
                   (tabela, arquivo, bytes, registros, importado_em, origem)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    table,
                    str(path),
                    path.stat().st_size,
                    records,
                    datetime.now().isoformat(timespec="seconds"),
                    origin,
                ),
            )
            conn.commit()
            total_records += records
            step_sec = time.time() - step_t0
            print(f"[{origin[:11]}] {table:<28}: {records:>10,} registros em {step_sec:5.1f}s")

        print("\nCriando indices nas tabelas raw...")
        create_raw_indexes(conn)
        conn.execute("PRAGMA optimize")
        conn.commit()

        print("Executando PRAGMA integrity_check...")
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Falha de integridade no banco: {integrity}")

    elapsed = time.time() - t0
    final_size = TARGET_DB.stat().st_size
    print(f"\n[OK] Ingestao concluida com sucesso em {elapsed:.1f}s!")
    print(f"Total de registros importados: {total_records:,}")
    print(f"Tamanho do banco gerado: {human_size(final_size)} ({TARGET_DB})")


if __name__ == "__main__":
    main()
