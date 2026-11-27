#!/usr/bin/env python3
"""Prepara no SQLite a base semanal das lojas para previsao com XGBoost.

O script transforma vendas e devolucoes classificadas em duas camadas:

* ``fato_venda_item``: granularidade movimento-item-tamanho;
* ``fato_demanda_periodo``: serie semanal densa por variante.

Tambem cria views sem vazamento temporal para treino, validacao, teste e
predicao de uma semana a frente. Nenhum CSV intermediario e gerado.
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import unicodedata
from datetime import date, datetime, timedelta
from pathlib import Path

from build_local_db import RETAIL_BRANCHES, apply_store_operation_rules, create_views


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "tcc_demanda_01_09.db"
REQUIRED_OBJECTS = {
    "dim_tempo",
    "dim_produto",
    "dim_variante",
    "dim_filial",
    "dim_operacao",
    "fato_venda_item",
    "fato_demanda_periodo",
    "vw_venda_classificada",
    "vw_ml_base",
}


def normalized_text(value: str) -> str:
    return "".join(
        char for char in unicodedata.normalize("NFKD", value.upper())
        if not unicodedata.combining(char)
    )


def collection_rule(value: str) -> tuple[str, int] | None:
    """Seleciona Fitness >= 2023 ou Verao 22-23 e posteriores."""
    text = normalized_text(value)
    numbers = [int(item) for item in re.findall(r"\d{2,4}", text)]
    if not numbers:
        return None
    year = next((number for number in numbers if number >= 1900), numbers[0])
    if year < 100:
        year += 2000
    if "FITNESS" in text and year >= 2023:
        return "FITNESS", year
    if "VERAO" in text and year >= 2022:
        return "VERAO", year
    return None


def selected_collections(conn: sqlite3.Connection) -> list[tuple[str, str, int]]:
    rows = conn.execute(
        "SELECT DISTINCT colecao_nome FROM dim_produto WHERE colecao_nome IS NOT NULL"
    )
    selected = []
    for (name,) in rows:
        rule = collection_rule(str(name))
        if rule:
            selected.append((str(name), rule[0], rule[1]))
    return sorted(selected)


def configure_collections(conn: sqlite3.Connection, collections: list[tuple[str, str, int]]) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS cfg_colecao_modelo (
               colecao_nome TEXT PRIMARY KEY,
               linha TEXT NOT NULL CHECK (linha IN ('FITNESS','VERAO')),
               ano_inicio INTEGER NOT NULL,
               ativa INTEGER NOT NULL DEFAULT 1 CHECK (ativa IN (0,1)),
               criterio TEXT NOT NULL
           )"""
    )
    conn.execute("DELETE FROM cfg_colecao_modelo")
    conn.executemany(
        """INSERT INTO cfg_colecao_modelo
           (colecao_nome,linha,ano_inicio,ativa,criterio)
           VALUES (?,?,?,1,?)""",
        [
            (name, line, year, "Fitness >= 2023; Verao >= temporada 22-23")
            for name, line, year in collections
        ],
    )


def table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}


def ensure_store_grain_schema(conn: sqlite3.Connection) -> None:
    """Migra fatos e previsoes antigos para a granularidade SKU-filial."""
    demand_needs_migration = "filial_sk" not in table_columns(conn, "fato_demanda_periodo")
    forecast_needs_migration = "filial_sk" not in table_columns(conn, "ml_previsao")
    if demand_needs_migration or forecast_needs_migration:
        conn.executescript(
            """DROP VIEW IF EXISTS vw_xgb_treino;
               DROP VIEW IF EXISTS vw_xgb_validacao;
               DROP VIEW IF EXISTS vw_xgb_teste;
               DROP VIEW IF EXISTS vw_xgb_predicao_h1;
               DROP VIEW IF EXISTS vw_xgb_dataset_h1;
               DROP VIEW IF EXISTS vw_ml_treino_h1;
               DROP VIEW IF EXISTS vw_ml_predicao;
               DROP VIEW IF EXISTS vw_ml_base;
               DROP VIEW IF EXISTS vw_demanda_empresa_periodo;"""
        )
    if demand_needs_migration:
        conn.execute("DROP TABLE fato_demanda_periodo")
        conn.execute(
            """CREATE TABLE fato_demanda_periodo (
                   periodo TEXT NOT NULL,
                   variante_sk INTEGER NOT NULL REFERENCES dim_variante(variante_sk),
                   produto_sk INTEGER NOT NULL REFERENCES dim_produto(produto_sk),
                   filial_sk INTEGER NOT NULL REFERENCES dim_filial(filial_sk),
                   quantidade_vendida REAL NOT NULL DEFAULT 0,
                   quantidade_devolvida REAL NOT NULL DEFAULT 0,
                   demanda_liquida REAL NOT NULL DEFAULT 0,
                   receita REAL, preco_medio REAL, estoque_inicial REAL,
                   estoque_final REAL, dias_sem_estoque INTEGER,
                   teve_ruptura INTEGER CHECK (teve_ruptura IN (0,1) OR teve_ruptura IS NULL),
                   idade_produto_periodos INTEGER,
                   PRIMARY KEY (periodo,variante_sk,filial_sk)
               )"""
        )
        conn.execute(
            "CREATE INDEX idx_fato_demanda_variante_periodo "
            "ON fato_demanda_periodo(filial_sk,variante_sk,periodo)"
        )
    if forecast_needs_migration:
        conn.execute("DROP TABLE ml_previsao")
        conn.execute(
            """CREATE TABLE ml_previsao (
                   previsao_id INTEGER PRIMARY KEY,
                   experimento_id INTEGER NOT NULL REFERENCES cfg_experimento(experimento_id),
                   origem_previsao TEXT NOT NULL,
                   periodo_previsto TEXT NOT NULL,
                   variante_sk INTEGER NOT NULL REFERENCES dim_variante(variante_sk),
                   filial_sk INTEGER NOT NULL REFERENCES dim_filial(filial_sk),
                   demanda_prevista REAL NOT NULL,
                   demanda_observada REAL, erro_absoluto REAL,
                   criado_em TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                   UNIQUE (experimento_id,origem_previsao,periodo_previsto,variante_sk,filial_sk)
               )"""
        )


def synchronize_store_operations(conn: sqlite3.Connection) -> None:
    apply_store_operation_rules(conn)
    conn.execute(
        """UPDATE dim_operacao
           SET classificacao=(SELECT c.classificacao FROM cfg_operacao_demanda c
                              WHERE c.empresa_codigo=dim_operacao.empresa_codigo
                                AND c.filial_codigo=dim_operacao.filial_codigo
                                AND c.operacao_codigo=dim_operacao.operacao_codigo),
               afeta_estoque=(SELECT c.afeta_estoque FROM cfg_operacao_demanda c
                              WHERE c.empresa_codigo=dim_operacao.empresa_codigo
                                AND c.filial_codigo=dim_operacao.filial_codigo
                                AND c.operacao_codigo=dim_operacao.operacao_codigo),
               sinal_estoque=(SELECT c.sinal_estoque FROM cfg_operacao_demanda c
                              WHERE c.empresa_codigo=dim_operacao.empresa_codigo
                                AND c.filial_codigo=dim_operacao.filial_codigo
                                AND c.operacao_codigo=dim_operacao.operacao_codigo),
               sinal_demanda=(SELECT c.sinal_demanda FROM cfg_operacao_demanda c
                              WHERE c.empresa_codigo=dim_operacao.empresa_codigo
                                AND c.filial_codigo=dim_operacao.filial_codigo
                                AND c.operacao_codigo=dim_operacao.operacao_codigo)
           WHERE filial_codigo BETWEEN 2 AND 6"""
    )


def iso_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use uma data no formato AAAA-MM-DD") from exc


def week_end(value: date) -> date:
    """Retorna o domingo da semana ISO que contem a data."""
    return value + timedelta(days=6 - value.weekday())


def last_complete_week_end(value: date) -> date:
    """Retorna o ultimo domingo que nao depende de dias posteriores a value."""
    if value.weekday() == 6:
        return value
    return value - timedelta(days=value.weekday() + 1)


def backup_database(db_path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup = db_path.with_name(f"{db_path.stem}.antes_xgboost_{stamp}{db_path.suffix}.bak")
    with sqlite3.connect(db_path) as source, sqlite3.connect(backup) as target:
        source.backup(target)
    return backup


def ensure_calendar(conn: sqlite3.Connection, start: date, end: date) -> None:
    month_names = (
        "", "Janeiro", "Fevereiro", "Marco", "Abril", "Maio", "Junho",
        "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
    )
    weekday_names = ("Segunda", "Terca", "Quarta", "Quinta", "Sexta", "Sabado", "Domingo")
    rows = []
    current = start
    while current <= end:
        iso_year, iso_week, iso_weekday = current.isocalendar()
        next_month = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
        rows.append(
            (
                int(current.strftime("%Y%m%d")), current.isoformat(), current.year,
                ((current.month - 1) // 3) + 1, current.month, month_names[current.month],
                iso_week, f"{iso_year:04d}-{iso_week:02d}", current.day, iso_weekday,
                weekday_names[iso_weekday - 1], week_end(current).isoformat(),
                (next_month - timedelta(days=1)).isoformat(), 0,
            )
        )
        current += timedelta(days=1)
    conn.executemany(
        """INSERT OR IGNORE INTO dim_tempo
        (tempo_sk,data,ano,trimestre,mes,nome_mes,semana_iso,ano_semana_iso,dia_mes,
         dia_semana,nome_dia_semana,fim_semana,fim_mes,feriado)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        rows,
    )
    conn.execute(
        """UPDATE dim_tempo
           SET feriado = EXISTS (
               SELECT 1 FROM raw_feriado f
               WHERE substr(f.FER_DTA, 1, 10) = dim_tempo.data
           )"""
    )


def create_xgboost_views(conn: sqlite3.Connection, train_end: date, validation_end: date) -> None:
    train_value = train_end.isoformat()
    validation_value = validation_end.isoformat()
    conn.executescript(
        f"""
        DROP VIEW IF EXISTS vw_xgb_treino;
        DROP VIEW IF EXISTS vw_xgb_validacao;
        DROP VIEW IF EXISTS vw_xgb_teste;
        DROP VIEW IF EXISTS vw_xgb_predicao_h1;
        DROP VIEW IF EXISTS vw_xgb_dataset_h1;

        CREATE VIEW vw_xgb_dataset_h1 AS
        WITH serie AS (
            SELECT b.*,
                   b.demanda_liquida AS demanda_lag_1,
                   LAG(b.demanda_liquida, 1) OVER w AS demanda_lag_2,
                   LAG(b.demanda_liquida, 3) OVER w AS demanda_lag_4,
                   LAG(b.demanda_liquida, 7) OVER w AS demanda_lag_8,
                   AVG(b.demanda_liquida) OVER (
                       PARTITION BY b.filial_sk, b.variante_sk ORDER BY b.periodo
                       ROWS BETWEEN 3 PRECEDING AND CURRENT ROW
                   ) AS media_movel_4,
                   AVG(b.demanda_liquida) OVER (
                       PARTITION BY b.filial_sk, b.variante_sk ORDER BY b.periodo
                       ROWS BETWEEN 7 PRECEDING AND CURRENT ROW
                   ) AS media_movel_8,
                   LEAD(b.periodo, 1) OVER w AS target_periodo,
                   LEAD(b.demanda_liquida, 1) OVER w AS target_demanda_h1
            FROM vw_ml_base b
            WINDOW w AS (PARTITION BY b.filial_sk, b.variante_sk ORDER BY b.periodo)
        ), feriados AS (
            SELECT fim_semana AS periodo, SUM(feriado) AS feriados_semana
            FROM dim_tempo GROUP BY fim_semana
        )
        SELECT s.periodo AS periodo_origem, s.target_periodo,
               s.variante_sk, s.produto_sk, s.filial_sk,
               s.modelo_codigo, s.grupo_codigo,
               s.colecao_codigo, s.cor_codigo, s.tamanho_posicao,
               CAST(strftime('%Y', s.target_periodo) AS INTEGER) AS target_ano,
               CAST(strftime('%m', s.target_periodo) AS INTEGER) AS target_mes,
               CAST(strftime('%W', s.target_periodo) AS INTEGER) + 1 AS target_semana,
               ((CAST(strftime('%m', s.target_periodo) AS INTEGER) - 1) / 3) + 1 AS target_trimestre,
               COALESCE(f.feriados_semana, 0) AS feriados_semana,
               s.demanda_lag_1, s.demanda_lag_2, s.demanda_lag_4, s.demanda_lag_8,
               s.media_movel_4, s.media_movel_8,
               s.quantidade_devolvida AS devolucao_lag_1,
               s.preco_medio AS preco_lag_1,
               s.estoque_final AS estoque_lag_1,
               s.dias_sem_estoque AS dias_sem_estoque_lag_1,
               s.teve_ruptura AS ruptura_lag_1,
               s.idade_produto_periodos + 1 AS idade_produto_periodos,
               s.target_demanda_h1,
               CASE
                   WHEN s.target_periodo <= '{train_value}' THEN 'TREINO'
                   WHEN s.target_periodo <= '{validation_value}' THEN 'VALIDACAO'
                   ELSE 'TESTE'
               END AS conjunto
        FROM serie s
        LEFT JOIN feriados f ON f.periodo = s.target_periodo
        WHERE s.target_demanda_h1 IS NOT NULL
          AND s.target_periodo = date(s.periodo, '+7 days');

        CREATE VIEW vw_xgb_treino AS
        SELECT * FROM vw_xgb_dataset_h1 WHERE conjunto = 'TREINO';

        CREATE VIEW vw_xgb_validacao AS
        SELECT * FROM vw_xgb_dataset_h1 WHERE conjunto = 'VALIDACAO';

        CREATE VIEW vw_xgb_teste AS
        SELECT * FROM vw_xgb_dataset_h1 WHERE conjunto = 'TESTE';

        CREATE VIEW vw_xgb_predicao_h1 AS
        WITH recursos AS (
            SELECT b.*,
                   b.demanda_liquida AS demanda_lag_1,
                   LAG(b.demanda_liquida, 1) OVER w AS demanda_lag_2,
                   LAG(b.demanda_liquida, 3) OVER w AS demanda_lag_4,
                   LAG(b.demanda_liquida, 7) OVER w AS demanda_lag_8,
                   AVG(b.demanda_liquida) OVER (
                       PARTITION BY b.filial_sk, b.variante_sk ORDER BY b.periodo
                       ROWS BETWEEN 3 PRECEDING AND CURRENT ROW
                   ) AS media_movel_4,
                   AVG(b.demanda_liquida) OVER (
                       PARTITION BY b.filial_sk, b.variante_sk ORDER BY b.periodo
                       ROWS BETWEEN 7 PRECEDING AND CURRENT ROW
                   ) AS media_movel_8,
                   ROW_NUMBER() OVER (
                       PARTITION BY b.filial_sk, b.variante_sk ORDER BY b.periodo DESC
                   ) AS ordem
            FROM vw_ml_base b
            WINDOW w AS (PARTITION BY b.filial_sk, b.variante_sk ORDER BY b.periodo)
        ), feriados AS (
            SELECT fim_semana AS periodo, SUM(feriado) AS feriados_semana
            FROM dim_tempo GROUP BY fim_semana
        )
        SELECT r.periodo AS periodo_origem, date(r.periodo, '+7 days') AS target_periodo,
               r.variante_sk, r.produto_sk, r.filial_sk,
               r.modelo_codigo, r.grupo_codigo,
               r.colecao_codigo, r.cor_codigo, r.tamanho_posicao,
               CAST(strftime('%Y', date(r.periodo, '+7 days')) AS INTEGER) AS target_ano,
               CAST(strftime('%m', date(r.periodo, '+7 days')) AS INTEGER) AS target_mes,
               CAST(strftime('%W', date(r.periodo, '+7 days')) AS INTEGER) + 1 AS target_semana,
               ((CAST(strftime('%m', date(r.periodo, '+7 days')) AS INTEGER) - 1) / 3) + 1 AS target_trimestre,
               COALESCE(f.feriados_semana, 0) AS feriados_semana,
               r.demanda_lag_1, r.demanda_lag_2, r.demanda_lag_4, r.demanda_lag_8,
               r.media_movel_4, r.media_movel_8,
               r.quantidade_devolvida AS devolucao_lag_1,
               r.preco_medio AS preco_lag_1,
               r.estoque_final AS estoque_lag_1,
               r.dias_sem_estoque AS dias_sem_estoque_lag_1,
               r.teve_ruptura AS ruptura_lag_1,
               r.idade_produto_periodos + 1 AS idade_produto_periodos
        FROM recursos r
        LEFT JOIN feriados f ON f.periodo = date(r.periodo, '+7 days')
        WHERE r.ordem = 1
          AND r.periodo = (SELECT MAX(periodo) FROM vw_ml_base);
        """
    )


def upsert_experiment(
    conn: sqlite3.Connection,
    start: date,
    train_end: date,
    validation_end: date,
    test_end: date,
    branches: tuple[int, ...],
) -> int:
    branch_label = "_".join(str(value) for value in branches)
    name = f"xgboost_lojas_{branch_label}_colecoes_recentes_h1"
    row = conn.execute("SELECT experimento_id FROM cfg_experimento WHERE nome = ?", (name,)).fetchone()
    if row:
        experiment_id = int(row[0])
        conn.execute(
            """UPDATE cfg_experimento
               SET periodicidade='W', horizonte_periodos=1, unidade_previsao='SKU_FILIAL',
                   data_inicio=?, fim_treino=?, fim_validacao=?, fim_teste=?,
                   target_utilizado='demanda_liquida', ativo=1
               WHERE experimento_id=?""",
            (start.isoformat(), train_end.isoformat(), validation_end.isoformat(), test_end.isoformat(), experiment_id),
        )
    else:
        cursor = conn.execute(
            """INSERT INTO cfg_experimento
               (nome,periodicidade,horizonte_periodos,unidade_previsao,data_inicio,
                fim_treino,fim_validacao,fim_teste,target_utilizado,ativo)
               VALUES (?,'W',1,'SKU_FILIAL',?,?,?,?, 'demanda_liquida',1)""",
            (name, start.isoformat(), train_end.isoformat(), validation_end.isoformat(), test_end.isoformat()),
        )
        experiment_id = int(cursor.lastrowid)
    return experiment_id


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument(
        "--filiais", default=",".join(map(str, RETAIL_BRANCHES)),
        help="Codigos das lojas separados por virgula; padrao: 2,3,4,5,6",
    )
    parser.add_argument("--inicio", type=iso_date)
    parser.add_argument("--fim", type=iso_date)
    parser.add_argument("--treino-fim", type=iso_date, default=date(2025, 12, 31))
    parser.add_argument("--validacao-fim", type=iso_date, default=date(2026, 4, 30))
    parser.add_argument("--include-partial-week", action="store_true")
    parser.add_argument("--replace", action="store_true", help="Recria os fatos existentes com backup")
    parser.add_argument("--no-backup", action="store_true", help="Nao cria backup antes da escrita")
    parser.add_argument("--dry-run", action="store_true", help="Valida e mostra o plano sem alterar o banco")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    db_path = args.db.resolve()
    if not db_path.is_file():
        raise SystemExit(f"Banco inexistente: {db_path}")

    try:
        branches = tuple(sorted({int(value.strip()) for value in args.filiais.split(",") if value.strip()}))
    except ValueError as exc:
        raise SystemExit("--filiais deve conter apenas codigos inteiros separados por virgula") from exc
    if not branches or set(branches) - set(RETAIL_BRANCHES):
        raise SystemExit("Use somente as lojas de varejo 2, 3, 4, 5 e 6")
    branch_placeholders = ",".join("?" for _ in branches)

    with sqlite3.connect(db_path) as conn:
        objects = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")
        }
        missing = REQUIRED_OBJECTS - objects
        if missing:
            raise SystemExit("Objetos obrigatorios ausentes: " + ", ".join(sorted(missing)))
        collections = selected_collections(conn)
        if not collections:
            raise SystemExit("Nenhuma colecao elegivel encontrada")
        collection_names = [row[0] for row in collections]
        collection_placeholders = ",".join("?" for _ in collection_names)
        eligible = conn.execute(
            f"""SELECT COUNT(*), MIN(substr(v.data_movimento,1,10)),
                       MAX(substr(v.data_movimento,1,10))
               FROM vw_venda_classificada v
               JOIN dim_produto p ON p.produto_sk=v.produto_sk
               WHERE v.filial_codigo IN ({branch_placeholders})
                 AND v.operacao_codigo IN (5,12)
                 AND COALESCE(status_movimento,'') <> 'C'
                 AND v.variante_sk IS NOT NULL AND v.produto_sk IS NOT NULL
                 AND v.filial_sk IS NOT NULL AND v.operacao_sk IS NOT NULL
                 AND p.colecao_nome IN ({collection_placeholders})""",
            (*branches, *collection_names),
        ).fetchone()
        existing_sales = conn.execute("SELECT COUNT(*) FROM fato_venda_item").fetchone()[0]
        existing_demand = conn.execute("SELECT COUNT(*) FROM fato_demanda_periodo").fetchone()[0]

    if not eligible or not eligible[0] or not eligible[1] or not eligible[2]:
        raise SystemExit("Nenhuma venda/devolucao elegivel encontrada para as lojas e colecoes")

    min_event_date = date.fromisoformat(eligible[1])
    max_event_date = date.fromisoformat(eligible[2])
    start_period = week_end(args.inicio or min_event_date)
    if args.fim:
        end_period = week_end(args.fim) if args.include_partial_week else last_complete_week_end(args.fim)
    elif args.include_partial_week:
        end_period = week_end(max_event_date)
    else:
        end_period = last_complete_week_end(max_event_date)

    if start_period > end_period:
        raise SystemExit("O periodo inicial ficou posterior ao periodo final")
    if not (args.treino_fim < args.validacao_fim < end_period):
        raise SystemExit("Use treino-fim < validacao-fim < fim da base")

    print(f"Banco: {db_path}")
    print("Lojas: " + ", ".join(map(str, branches)))
    print(f"Colecoes selecionadas: {len(collections)}")
    for name, line, year in collections:
        print(f"  {line} {year}: {name}")
    print(f"Eventos elegiveis: {eligible[0]:,}")
    print(f"Periodo semanal: {start_period} a {end_period}")
    print(f"Treino ate: {args.treino_fim}; validacao ate: {args.validacao_fim}; teste ate: {end_period}")
    print(f"Fatos existentes: venda_item={existing_sales:,}; demanda_periodo={existing_demand:,}")
    if args.dry_run:
        print("Plano concluido; o SQLite nao foi alterado.")
        return
    if (existing_sales or existing_demand) and not args.replace:
        raise SystemExit("Os fatos ja possuem dados. Use --replace para recriar com backup.")

    if not args.no_backup:
        backup = backup_database(db_path)
        print(f"Backup criado: {backup}")

    with sqlite3.connect(db_path, timeout=60) as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_prf_empresa_produto_filial ON raw_produtofilial(PRF_EMP,PRF_PRO,PRF_FIL)")
        ensure_store_grain_schema(conn)
        synchronize_store_operations(conn)
        configure_collections(conn, collections)
        create_views(conn)
        ensure_calendar(conn, start_period - timedelta(days=6), end_period + timedelta(days=7))

        conn.execute("DELETE FROM fato_demanda_periodo")
        print("Preparando itens de vendas e devolucoes...", flush=True)
        conn.execute("DELETE FROM fato_venda_item")
        conn.execute(
            f"""INSERT INTO fato_venda_item
            (movimento_codigo,movimento_item_codigo,nota_fiscal_codigo,nota_fiscal_item_codigo,
             tempo_sk,produto_sk,variante_sk,filial_sk,operacao_sk,
             quantidade_vendida,quantidade_devolvida,quantidade_liquida,
             preco_unitario,valor_bruto,valor_liquido,status_movimento,status_item)
            SELECT v.movimento_codigo, v.movimento_item_codigo,
                   v.nota_fiscal_codigo, v.nota_fiscal_item_codigo,
                   t.tempo_sk, v.produto_sk, v.variante_sk, v.filial_sk, v.operacao_sk,
                   CASE WHEN v.classificacao='VENDA' THEN ABS(v.quantidade) ELSE 0 END,
                   CASE WHEN v.classificacao='DEVOLUCAO_VENDA' THEN ABS(v.quantidade) ELSE 0 END,
                   CASE WHEN v.classificacao='VENDA' THEN ABS(v.quantidade)
                        ELSE -ABS(v.quantidade) END,
                   COALESCE(v.preco_unitario,v.preco_cadastro),
                   ABS(v.quantidade) * COALESCE(v.preco_unitario,v.preco_cadastro,0),
                   CASE WHEN v.classificacao='VENDA' THEN 1 ELSE -1 END
                       * ABS(v.quantidade) * COALESCE(v.preco_unitario,v.preco_cadastro,0),
                   v.status_movimento, v.status_item
            FROM vw_venda_classificada v
            JOIN dim_tempo t ON t.data=substr(v.data_movimento,1,10)
            JOIN dim_produto p ON p.produto_sk=v.produto_sk
            JOIN cfg_colecao_modelo cc ON cc.colecao_nome=p.colecao_nome AND cc.ativa=1
            WHERE v.filial_codigo IN ({branch_placeholders})
              AND v.classificacao IN ('VENDA','DEVOLUCAO_VENDA')
              AND v.sinal_demanda IN (1,-1)
              AND COALESCE(v.status_movimento,'') <> 'C'
              AND v.variante_sk IS NOT NULL AND v.produto_sk IS NOT NULL
              AND v.filial_sk IS NOT NULL AND v.operacao_sk IS NOT NULL
              AND t.fim_semana BETWEEN ? AND ?""",
            (*branches, start_period.isoformat(), end_period.isoformat()),
        )

        print("Agregando eventos semanais e limites das series...", flush=True)
        conn.executescript(
            """DROP TABLE IF EXISTS temp.tmp_eventos_semanais;
               DROP TABLE IF EXISTS temp.tmp_limites_variantes;
               CREATE TEMP TABLE tmp_eventos_semanais AS
               SELECT t.fim_semana AS periodo, f.variante_sk, f.produto_sk, f.filial_sk,
                      SUM(f.quantidade_vendida) AS quantidade_vendida,
                      SUM(f.quantidade_devolvida) AS quantidade_devolvida,
                      SUM(f.quantidade_liquida) AS demanda_liquida,
                      SUM(f.valor_liquido) AS receita,
                      CASE WHEN SUM(f.quantidade_vendida)=0 THEN NULL
                           ELSE SUM(CASE WHEN f.quantidade_vendida>0 THEN f.valor_bruto ELSE 0 END)
                                / SUM(f.quantidade_vendida) END AS preco_medio
               FROM fato_venda_item f
               JOIN dim_tempo t ON t.tempo_sk=f.tempo_sk
               GROUP BY t.fim_semana,f.variante_sk,f.produto_sk,f.filial_sk;

               CREATE INDEX temp.idx_eventos_variante_periodo
               ON tmp_eventos_semanais(filial_sk,variante_sk,periodo);

               CREATE TEMP TABLE tmp_limites_variantes AS
               SELECT e.variante_sk,e.produto_sk,e.filial_sk,
                      MIN(e.periodo) AS primeiro_periodo,
                      CASE
                        WHEN p.produto_situacao='A'
                         AND COALESCE(v.variante_situacao,'')<>'HISTORICO_SEM_CADASTRO_ATUAL'
                         AND EXISTS (
                             SELECT 1 FROM dim_filial fi
                             JOIN raw_produtofilial pf
                               ON pf.PRF_EMP=p.empresa_codigo
                              AND pf.PRF_PRO=p.produto_codigo
                              AND pf.PRF_FIL=fi.filial_codigo
                             WHERE fi.filial_sk=e.filial_sk
                         )
                        THEN NULL
                        ELSE MAX(e.periodo)
                      END AS ultimo_periodo_historico
               FROM tmp_eventos_semanais e
               JOIN dim_variante v ON v.variante_sk=e.variante_sk
               JOIN dim_produto p ON p.produto_sk=e.produto_sk
               GROUP BY e.variante_sk,e.produto_sk,e.filial_sk;
            """
        )

        conn.execute(
            """WITH RECURSIVE semanas(periodo) AS (
                   SELECT ?
                   UNION ALL
                   SELECT date(periodo,'+7 days') FROM semanas WHERE periodo < ?
               ), estoque AS (
                   SELECT periodo,variante_sk,filial_sk,
                          SUM(estoque_inicial) estoque_inicial,
                          SUM(estoque_final) estoque_final,
                          MAX(dias_sem_estoque) dias_sem_estoque,
                          MAX(teve_ruptura) teve_ruptura
                   FROM fato_estoque_snapshot
                   GROUP BY periodo,variante_sk,filial_sk
               ), base AS (
                   SELECT s.periodo,l.variante_sk,l.produto_sk,l.filial_sk,
                          COALESCE(e.quantidade_vendida,0) quantidade_vendida,
                          COALESCE(e.quantidade_devolvida,0) quantidade_devolvida,
                          COALESCE(e.demanda_liquida,0) demanda_liquida,
                          COALESCE(e.receita,0) receita,
                          e.preco_medio preco_evento,
                          x.estoque_inicial,x.estoque_final,
                          x.dias_sem_estoque,x.teve_ruptura,
                          MAX(0,CAST((julianday(s.periodo)-julianday(
                              COALESCE(NULLIF(p.data_cadastro,''),l.primeiro_periodo)
                          ))/7 AS INTEGER)) idade_produto_periodos
                   FROM tmp_limites_variantes l
                   JOIN semanas s
                     ON s.periodo>=l.primeiro_periodo
                    AND s.periodo<=COALESCE(l.ultimo_periodo_historico,?)
                   JOIN dim_produto p ON p.produto_sk=l.produto_sk
                   LEFT JOIN tmp_eventos_semanais e
                     ON e.periodo=s.periodo AND e.variante_sk=l.variante_sk
                    AND e.filial_sk=l.filial_sk
                   LEFT JOIN estoque x
                     ON x.periodo=s.periodo AND x.variante_sk=l.variante_sk
                    AND x.filial_sk=l.filial_sk
               ), grupos_preco AS (
                   SELECT base.*,
                          COUNT(preco_evento) OVER (
                              PARTITION BY filial_sk,variante_sk ORDER BY periodo
                              ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
                          ) grupo_preco
                   FROM base
               )
               INSERT INTO fato_demanda_periodo
               (periodo,variante_sk,produto_sk,filial_sk,
                quantidade_vendida,quantidade_devolvida,
                demanda_liquida,receita,preco_medio,estoque_inicial,estoque_final,
                dias_sem_estoque,teve_ruptura,idade_produto_periodos)
               SELECT periodo,variante_sk,produto_sk,filial_sk,
                      quantidade_vendida,quantidade_devolvida,demanda_liquida,receita,
                      MAX(preco_evento) OVER (
                          PARTITION BY filial_sk,variante_sk,grupo_preco
                      ) preco_medio,
                      estoque_inicial,estoque_final,dias_sem_estoque,teve_ruptura,
                      idade_produto_periodos
               FROM grupos_preco""",
            (start_period.isoformat(), end_period.isoformat(), end_period.isoformat()),
        )

        print("Series preenchidas. Criando views e conferindo volumes...", flush=True)
        create_xgboost_views(conn, args.treino_fim, args.validacao_fim)
        experiment_id = upsert_experiment(
            conn, start_period, args.treino_fim, args.validacao_fim, end_period, branches
        )
        conn.execute("PRAGMA optimize")
        conn.commit()

        counts = {
            "fato_venda_item": conn.execute("SELECT COUNT(*) FROM fato_venda_item").fetchone()[0],
            "fato_demanda_periodo": conn.execute("SELECT COUNT(*) FROM fato_demanda_periodo").fetchone()[0],
            "treino": conn.execute("SELECT COUNT(*) FROM vw_xgb_treino").fetchone()[0],
            "validacao": conn.execute("SELECT COUNT(*) FROM vw_xgb_validacao").fetchone()[0],
            "teste": conn.execute("SELECT COUNT(*) FROM vw_xgb_teste").fetchone()[0],
            "predicao": conn.execute("SELECT COUNT(*) FROM vw_xgb_predicao_h1").fetchone()[0],
        }
        branch_counts = list(
            conn.execute(
                """SELECT fi.filial_codigo,COUNT(*),SUM(d.quantidade_vendida)
                   FROM fato_demanda_periodo d JOIN dim_filial fi USING(filial_sk)
                   GROUP BY fi.filial_codigo ORDER BY fi.filial_codigo"""
            )
        )
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]

    print(f"Experimento: {experiment_id}")
    for name, total in counts.items():
        print(f"[ok] {name}: {total:,}")
    for branch, rows, sold in branch_counts:
        print(f"[ok] Loja {branch}: {rows:,} semanas-SKU; {sold:,.0f} pecas vendidas")
    print(f"[ok] Integridade: {integrity}")
    print("[ok] Base semanal pronta para leitura direta pelo Python/XGBoost.")


if __name__ == "__main__":
    main()
