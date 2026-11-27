#!/usr/bin/env python3
"""Converte os INSERTs do Firebird/IBExpert e prepara um banco SQLite local."""

from __future__ import annotations

import argparse
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterator

from build_local_db import (
    ANALYTICS_SCHEMA,
    RAW_TABLES,
    create_raw_indexes,
    create_views,
    populate_dimensions,
    populate_missing_variants_from_movements,
)
from cleanup_sql_exports import DEFAULT_SOURCE, KEEP_TABLES, human_size


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "tcc_demanda_27_08.db"
INSERT_RE = re.compile(
    r"^\s*INSERT\s+INTO\s+([A-Za-z0-9_$]+)\s*\((.*?)\)\s*"
    r"VALUES\s*\((.*)\)\s*;\s*$",
    re.IGNORECASE | re.DOTALL,
)
INTEGER_RE = re.compile(r"^[+-]?\d+$")
FLOAT_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\d*\.\d+)(?:[Ee][+-]?\d+)?$")


def quote_identifier(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def statement_is_complete(text: str) -> bool:
    in_string = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == "'":
            if in_string and index + 1 < len(text) and text[index + 1] == "'":
                index += 2
                continue
            in_string = not in_string
        elif char == ";" and not in_string:
            return True
        index += 1
    return False


def detect_encoding(path: Path) -> str:
    # Alguns exports parecem UTF-8 nas amostras, mas contem bytes CP1252 em
    # outros pontos. Validar o arquivo inteiro evita interromper uma carga
    # longa depois que varias tabelas ja foram importadas.
    try:
        with path.open("r", encoding="utf-8-sig", errors="strict", newline="") as handle:
            while handle.read(1024 * 1024):
                pass
        return "utf-8-sig"
    except UnicodeDecodeError:
        return "cp1252"


def iter_statements(path: Path) -> Iterator[tuple[int, str]]:
    buffer: list[str] = []
    start_line = 0
    with path.open("r", encoding=detect_encoding(path), errors="strict", newline="") as handle:
        for line_number, line in enumerate(handle, start=1):
            if not buffer and not line.lstrip().upper().startswith("INSERT INTO"):
                continue
            if not buffer:
                start_line = line_number
            buffer.append(line)
            statement = "".join(buffer)
            if statement_is_complete(statement):
                yield start_line, statement.strip()
                buffer.clear()
        if buffer:
            raise ValueError(f"Instrucao incompleta em {path.name}, linha {start_line}")


def split_values(text: str) -> list[str]:
    values: list[str] = []
    current: list[str] = []
    in_string = False
    index = 0
    while index < len(text):
        char = text[index]
        if char == "'":
            current.append(char)
            if in_string and index + 1 < len(text) and text[index + 1] == "'":
                current.append("'")
                index += 2
                continue
            in_string = not in_string
        elif char == "," and not in_string:
            values.append("".join(current).strip())
            current.clear()
        else:
            current.append(char)
        index += 1
    if in_string:
        raise ValueError("Texto SQL com aspas nao fechadas")
    values.append("".join(current).strip())
    return values


def convert_literal(token: str) -> object:
    upper = token.upper()
    if upper == "NULL":
        return None
    if upper == "TRUE":
        return 1
    if upper == "FALSE":
        return 0
    if len(token) >= 2 and token[0] == "'" and token[-1] == "'":
        return token[1:-1].replace("''", "'")
    if len(token) >= 3 and token[0].upper() == "X" and token[1] == "'" and token[-1] == "'":
        return bytes.fromhex(token[2:-1])
    if INTEGER_RE.fullmatch(token):
        return int(token)
    if FLOAT_RE.fullmatch(token):
        return float(token)
    raise ValueError(f"Literal Firebird nao reconhecido: {token[:120]}")


def parse_insert(statement: str) -> tuple[str, list[str], tuple[object, ...]]:
    match = INSERT_RE.match(statement)
    if not match:
        raise ValueError(f"INSERT nao reconhecido: {statement[:160]}")
    table = match.group(1).upper()
    columns = [column.strip().upper() for column in match.group(2).split(",")]
    tokens = split_values(match.group(3))
    if len(columns) != len(tokens):
        raise ValueError(f"{table}: {len(columns)} colunas e {len(tokens)} valores")
    return table, columns, tuple(convert_literal(token) for token in tokens)


def import_table(conn: sqlite3.Connection, path: Path, batch_size: int) -> int:
    statements = iter_statements(path)
    try:
        first_line, first_statement = next(statements)
    except StopIteration:
        return 0
    table, columns, first_values = parse_insert(first_statement)
    if table != path.stem.upper():
        raise ValueError(f"{path.name}: contem INSERT de {table}")
    raw_table = f"raw_{table.lower()}"
    column_sql = ", ".join(quote_identifier(column) for column in columns)
    conn.execute(f"CREATE TABLE IF NOT EXISTS {quote_identifier(raw_table)} ({column_sql})")
    placeholders = ",".join("?" for _ in columns)
    insert_sql = (
        f"INSERT INTO {quote_identifier(raw_table)} ({column_sql}) VALUES ({placeholders})"
    )
    batch = [first_values]
    total = 0
    for line_number, statement in statements:
        parsed_table, parsed_columns, values = parse_insert(statement)
        if parsed_table != table or parsed_columns != columns:
            raise ValueError(f"Estrutura divergente em {path.name}, linha {line_number}")
        batch.append(values)
        if len(batch) >= batch_size:
            conn.executemany(insert_sql, batch)
            total += len(batch)
            batch.clear()
    if batch:
        conn.executemany(insert_sql, batch)
        total += len(batch)
    return total


def backup_existing(path: Path) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = path.with_name(f"{path.stem}.antes_importacao_{timestamp}{path.suffix}.bak")
    with sqlite3.connect(path) as source, sqlite3.connect(backup) as target:
        source.backup(target)
    path.unlink()
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(path) + suffix)
        if sidecar.exists():
            sidecar.unlink()
    return backup


def select_files(source: Path, table_filter: set[str] | None) -> list[Path]:
    tables = KEEP_TABLES if table_filter is None else KEEP_TABLES & table_filter
    return [
        source / f"{table}.sql"
        for table in sorted(tables)
        if (source / f"{table}.sql").is_file() and (source / f"{table}.sql").stat().st_size > 0
    ]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--replace", action="store_true", help="Faz backup do banco existente e recria")
    parser.add_argument("--raw-only", action="store_true", help="Importa somente as tabelas raw")
    parser.add_argument("--tables", help="Lista opcional separada por virgulas, util para testes")
    parser.add_argument("--batch-size", type=int, default=5_000)
    parser.add_argument("--plan", action="store_true", help="Mostra o plano sem criar o banco")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    source = args.source.resolve()
    db_path = args.db.resolve()
    if not source.is_dir():
        raise SystemExit(f"Diretorio inexistente: {source}")
    if db_path.suffix.lower() not in {".db", ".sqlite", ".sqlite3"}:
        raise SystemExit("O arquivo de destino deve ter extensao .db, .sqlite ou .sqlite3")
    table_filter = None
    if args.tables:
        table_filter = {value.strip().upper() for value in args.tables.split(",") if value.strip()}
        unknown = table_filter - KEEP_TABLES
        if unknown:
            raise SystemExit(f"Tabelas fora da lista util: {', '.join(sorted(unknown))}")
    files = select_files(source, table_filter)
    total_size = sum(path.stat().st_size for path in files)
    print(f"Arquivos selecionados: {len(files)} ({human_size(total_size)})")
    for path in files:
        print(f"  {path.name}: {human_size(path.stat().st_size)}")
    if args.plan:
        print("Plano concluido; o SQLite nao foi alterado.")
        return
    if not files:
        raise SystemExit("Nenhum arquivo SQL util encontrado")
    if db_path.exists():
        if not args.replace:
            raise SystemExit(f"Banco ja existe: {db_path}. Use --replace para recriar com backup.")
        backup = backup_existing(db_path)
        print(f"Backup criado: {backup}")
    db_path.parent.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS _import_manifest (
                   tabela TEXT PRIMARY KEY, arquivo TEXT NOT NULL, bytes INTEGER NOT NULL,
                   registros INTEGER NOT NULL, importado_em TEXT NOT NULL
               )"""
        )
        for path in files:
            total = import_table(conn, path, args.batch_size)
            conn.execute(
                """INSERT OR REPLACE INTO _import_manifest
                   (tabela, arquivo, bytes, registros, importado_em)
                   VALUES (?, ?, ?, ?, ?)""",
                (path.stem.upper(), str(path), path.stat().st_size, total, datetime.now().isoformat(timespec="seconds")),
            )
            conn.commit()
            print(f"[carga] {path.stem}: {total:,} registros")

        if not args.raw_only:
            imported = {path.stem.upper() for path in files}
            missing = set(RAW_TABLES) - imported
            if missing:
                raise RuntimeError(
                    "Tabelas obrigatorias ausentes para a camada analitica: " + ", ".join(sorted(missing))
                )
            create_raw_indexes(conn)
            conn.executescript(ANALYTICS_SCHEMA.read_text(encoding="utf-8"))
            populate_dimensions(conn)
            create_views(conn)
            historical_variants = populate_missing_variants_from_movements(conn)
            print(f"[carga] Variantes historicas recuperadas: {historical_variants:,}")
        conn.execute("PRAGMA optimize")
        conn.commit()
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        if integrity != "ok":
            raise RuntimeError(f"Falha no integrity_check: {integrity}")
    print(f"[ok] Banco SQLite preparado: {db_path}")


if __name__ == "__main__":
    main()
