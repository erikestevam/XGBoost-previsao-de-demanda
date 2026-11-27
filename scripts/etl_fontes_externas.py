#!/usr/bin/env python3
"""ETL reexecutavel para integracao de bases externas (IBGE/SIDRA e INMET) ao SQLite."""

from __future__ import annotations

import csv
import json
import re
import sqlite3
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = ROOT / "database" / "tcc_demanda_25_10.db"
SIDRA_PATH = ROOT / "tabela8882.xlsx"
INMET_DIR = ROOT / "Inmet"
GEO_POINTS_PATH = ROOT / "metadata" / "pontos_filiais_20261015.json"
GEO_CONFIRMED_PATH = ROOT / "metadata" / "filiais_geografia_confirmada.json"

MONTH_MAP = {
    "janeiro": "01", "fevereiro": "02", "março": "03", "marco": "03",
    "abril": "04", "maio": "05", "junho": "06",
    "julho": "07", "agosto": "08", "setembro": "09",
    "outubro": "10", "novembro": "11", "dezembro": "12",
}

TARGET_STATIONS = {
    "A617": {"nome": "ALEGRE", "uf": "ES", "filiais": [2, 3]},
    "A613": {"nome": "SANTA TERESA", "uf": "ES", "filiais": [4]},
    "A736": {"nome": "ARIRANHA", "uf": "SP", "filiais": [5]},
    "A867": {"nome": "ARARANGUA", "uf": "SC", "filiais": [6]},
}


def parse_float(val: str | None) -> float | None:
    if val is None:
        return None
    val_clean = str(val).strip().replace(",", ".")
    if not val_clean or val_clean in {"-", "..", "...", "X", "-9999", "-9999.0"}:
        return None
    try:
        return float(val_clean)
    except ValueError:
        return None


def extract_sidra_8882(excel_path: Path) -> list[dict]:
    """Extrai todas as series da tabela 8882 com suporte a correcao de caracteres em nomes de abas."""
    print(f"Extraindo SIDRA 8882 de {excel_path.name}...")
    try:
        import openpyxl
    except ImportError:
        raise RuntimeError("openpyxl nao instalado. Execute no ambiente .venv_linux.")

    # Cria copia sanitizada temporaria se necessario devido a '/' nos titulos de abas
    fixed_path = excel_path.parent / "tabela8882_fixed.xlsx"
    if not fixed_path.exists() or fixed_path.stat().st_mtime < excel_path.stat().st_mtime:
        with zipfile.ZipFile(excel_path, "r") as zin:
            with zipfile.ZipFile(fixed_path, "w") as zout:
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename == "xl/workbook.xml":
                        data = re.sub(rb'name=\"([^\"]*)/([^\"]*)\"', rb'name=\"\1-\2\"', data)
                    zout.writestr(item, data)

    wb = openpyxl.load_workbook(fixed_path, data_only=True)
    records: list[dict] = []

    for sheet_name in wb.sheetnames:
        if sheet_name == "Notas":
            continue
        ws = wb[sheet_name]
        var_header = str(ws.cell(2, 1).value or "").replace("Variável - ", "").strip()

        # Determinar colunas de meses
        max_col = ws.max_column
        col = 5
        while col <= max_col:
            m_val = ws.cell(4, col).value
            if not m_val:
                col += 1
                continue
            m_str = str(m_val).strip()
            # Formato esperado: 'mes YYYY'
            parts = m_str.split()
            if len(parts) == 2 and parts[0].lower() in MONTH_MAP:
                ano_mes = f"{parts[1]}-{MONTH_MAP[parts[0].lower()]}"
            else:
                col += 1
                continue

            # Para cada mes, existem 4 colunas:
            # col + 0: Valor Receita nominal
            # col + 1: Unidade Receita nominal
            # col + 2: Valor Volume de vendas
            # col + 3: Unidade Volume de vendas
            for r in range(6, 10):
                nivel = ws.cell(r, 1).value
                cod_terr = int(ws.cell(r, 2).value)
                nome_terr = str(ws.cell(r, 3).value).strip()
                atividade = str(ws.cell(r, 4).value).strip()

                val_rec_raw = ws.cell(r, col).value
                unid_rec = str(ws.cell(r, col + 1).value or "").strip()
                val_vol_raw = ws.cell(r, col + 2).value
                unid_vol = str(ws.cell(r, col + 3).value or "").strip()

                # Registro Receita
                rec_float = parse_float(str(val_rec_raw)) if val_rec_raw is not None else None
                records.append({
                    "territorio_nivel": nivel,
                    "territorio_cod": cod_terr,
                    "territorio_nome": nome_terr,
                    "atividade": atividade,
                    "indicador": var_header,
                    "variavel": "Receita nominal de vendas",
                    "ano_mes": ano_mes,
                    "valor": rec_float,
                    "unidade": unid_rec,
                    "simbolo_original": str(val_rec_raw).strip() if rec_float is None and val_rec_raw is not None else None,
                })

                # Registro Volume
                vol_float = parse_float(str(val_vol_raw)) if val_vol_raw is not None else None
                records.append({
                    "territorio_nivel": nivel,
                    "territorio_cod": cod_terr,
                    "territorio_nome": nome_terr,
                    "atividade": atividade,
                    "indicador": var_header,
                    "variavel": "Volume de vendas",
                    "ano_mes": ano_mes,
                    "valor": vol_float,
                    "unidade": unid_vol,
                    "simbolo_original": str(val_vol_raw).strip() if vol_float is None and val_vol_raw is not None else None,
                })
            col += 4

    print(f"  SIDRA: {len(records):,} registros extraídos.")
    return records


def find_inmet_files(inmet_dir: Path) -> list[tuple[str, Path]]:
    """Encontra os arquivos mais completos para as 4 estacoes candidatas."""
    files_by_key: dict[tuple[str, int], Path] = {}

    for path in inmet_dir.rglob("*.CSV"):
        name = path.name.upper()
        for cod in TARGET_STATIONS:
            if f"_{cod}_" in name:
                # Extrair ano do nome do arquivo
                m = re.search(r"(\d{4})", name)
                if m:
                    year = int(m.group(1))
                    key = (cod, year)
                    # Se ja existe, preferir o arquivo que cobre ate 30-09 em 2026
                    if key not in files_by_key:
                        files_by_key[key] = path
                    else:
                        current_size = files_by_key[key].stat().st_size
                        if path.stat().st_size > current_size:
                            files_by_key[key] = path

    result = []
    for (cod, year), path in sorted(files_by_key.items()):
        result.append((cod, path))
    return result


def extract_inmet_weather(inmet_dir: Path) -> tuple[list[dict], list[dict], list[dict]]:
    """Extrai observacoes horarias e agrega estatisticas diarias por estacao."""
    print("Extraindo dados meteorologicos INMET...")
    inmet_files = find_inmet_files(inmet_dir)
    print(f"  Arquivos INMET selecionados: {len(inmet_files)}")

    estacoes_info: dict[str, dict] = {}
    hourly_records: list[dict] = []
    daily_buckets: dict[tuple[str, str], list[dict]] = {}

    for cod, path in inmet_files:
        with path.open("r", encoding="latin-1", errors="replace") as f:
            lines = [f.readline() for _ in range(8)]
            meta = {}
            for line in lines:
                parts = line.strip().split(";")
                if len(parts) >= 2:
                    k = parts[0].strip().upper()
                    v = parts[1].strip()
                    meta[k] = v

            if cod not in estacoes_info:
                lat = parse_float(meta.get("LATITUDE:"))
                lon = parse_float(meta.get("LONGITUDE:"))
                alt = parse_float(meta.get("ALTITUDE:"))
                estacoes_info[cod] = {
                    "estacao_cod": cod,
                    "estacao_nome": meta.get("ESTACAO:", TARGET_STATIONS[cod]["nome"]),
                    "uf": meta.get("UF:", TARGET_STATIONS[cod]["uf"]),
                    "latitude": lat,
                    "longitude": lon,
                    "altitude": alt,
                    "data_fundacao": meta.get("DATA DE FUNDACAO:", ""),
                }

            reader = csv.reader(f, delimiter=";")
            header = next(reader)
            # Mapear indices das colunas
            # Data;Hora UTC;PRECIPITACAO TOTAL;...;TEMPERATURA DO AR;...
            c_data = 0
            c_hora = 1
            c_chuva = 2
            c_temp = 7
            c_tmax = 9
            c_tmin = 10
            c_umid = 15
            c_vent = 18

            for row in reader:
                if not row or len(row) < 8:
                    continue
                d_str = row[c_data].strip().replace("/", "-")
                if not re.match(r"^\d{4}-\d{2}-\d{2}$", d_str):
                    continue
                h_str = row[c_hora].strip()[:4]
                hora_utc = f"{h_str[:2]}:{h_str[2:]}" if len(h_str) >= 4 else "00:00"

                chuva = parse_float(row[c_chuva]) if len(row) > c_chuva else None
                temp = parse_float(row[c_temp]) if len(row) > c_temp else None
                tmax = parse_float(row[c_tmax]) if len(row) > c_tmax else None
                tmin = parse_float(row[c_tmin]) if len(row) > c_tmin else None
                umid = parse_float(row[c_umid]) if len(row) > c_umid else None
                vent = parse_float(row[c_vent]) if len(row) > c_vent else None

                rec = {
                    "estacao_cod": cod,
                    "data": d_str,
                    "hora_utc": hora_utc,
                    "temp_ar": temp,
                    "temp_max": tmax,
                    "temp_min": tmin,
                    "precipitacao_mm": chuva,
                    "umidade_relativa": umid,
                    "vento_velocidade": vent,
                }
                hourly_records.append(rec)

                key = (cod, d_str)
                if key not in daily_buckets:
                    daily_buckets[key] = []
                daily_buckets[key].append(rec)

    # Agregar diario
    daily_records: list[dict] = []
    for (cod, d_str), group in daily_buckets.items():
        temps = [r["temp_ar"] for r in group if r["temp_ar"] is not None]
        tmaxs = [r["temp_max"] for r in group if r["temp_max"] is not None]
        tmins = [r["temp_min"] for r in group if r["temp_min"] is not None]
        chuvas = [r["precipitacao_mm"] for r in group if r["precipitacao_mm"] is not None]
        umids = [r["umidade_relativa"] for r in group if r["umidade_relativa"] is not None]
        ventos = [r["vento_velocidade"] for r in group if r["vento_velocidade"] is not None]

        temp_media = round(sum(temps) / len(temps), 2) if temps else None
        temp_max = max(tmaxs) if tmaxs else (max(temps) if temps else None)
        temp_min = min(tmins) if tmins else (min(temps) if temps else None)
        chuva_total = round(sum(chuvas), 2) if chuvas else (0.0 if len(chuvas) >= 18 else None)
        umid_media = round(sum(umids) / len(umids), 2) if umids else None
        vento_medio = round(sum(ventos) / len(ventos), 2) if ventos else None

        daily_records.append({
            "estacao_cod": cod,
            "data": d_str,
            "temp_media": temp_media,
            "temp_max": temp_max,
            "temp_min": temp_min,
            "chuva_total_mm": chuva_total,
            "umidade_relativa_media": umid_media,
            "vento_velocidade_media": vento_medio,
            "leituras_temp": len(temps),
            "leituras_chuva": len(chuvas),
            "horas_registradas": len(group),
        })

    print(f"  INMET: {len(estacoes_info)} estacoes, {len(hourly_records):,} horas, {len(daily_records):,} dias agregados.")
    return list(estacoes_info.values()), daily_records, hourly_records


def build_filial_geografia() -> list[dict]:
    """Monta os dados geograficos confirmados das filiais e vinculo com estacoes."""
    branches_meta = [
        {
            "filial_cod": 1,
            "nome_filial": "Matriz / Fábrica",
            "tipo": "MATRIZ_FABRICA",
            "municipio": "Jerônimo Monteiro",
            "uf": "ES",
            "ibge_cod": 3203106,
            "latitude": -20.7902029,
            "longitude": -41.3970771,
            "estacao_inmet_cod": "A617",
            "estacao_inmet_nome": "ALEGRE",
            "distancia_km": 10.51,
            "endereco": "Avenida Doutor José Farah, 549, Centro, Jerônimo Monteiro, ES",
        },
        {
            "filial_cod": 2,
            "nome_filial": "Loja Jerônimo Monteiro",
            "tipo": "LOJA_FISICA",
            "municipio": "Jerônimo Monteiro",
            "uf": "ES",
            "ibge_cod": 3203106,
            "latitude": -20.7902029,
            "longitude": -41.3970771,
            "estacao_inmet_cod": "A617",
            "estacao_inmet_nome": "ALEGRE",
            "distancia_km": 10.51,
            "endereco": "Avenida Doutor José Farah, 549, Centro, Jerônimo Monteiro, ES",
        },
        {
            "filial_cod": 3,
            "nome_filial": "Loja Muqui",
            "tipo": "LOJA_FISICA",
            "municipio": "Muqui",
            "uf": "ES",
            "ibge_cod": 3203809,
            "latitude": -20.9505788,
            "longitude": -41.3448163,
            "estacao_inmet_cod": "A617",
            "estacao_inmet_nome": "ALEGRE",
            "distancia_km": 26.81,
            "endereco": "Avenida Vieira Machado, 357, Loja 07, Centro, Muqui, ES",
        },
        {
            "filial_cod": 4,
            "nome_filial": "Loja Colatina (Shopping Moda Brasil)",
            "tipo": "LOJA_FISICA",
            "municipio": "Colatina",
            "uf": "ES",
            "ibge_cod": 3201506,
            "latitude": -19.493372,
            "longitude": -40.631653,
            "estacao_inmet_cod": "A613",
            "estacao_inmet_nome": "SANTA TERESA",
            "distancia_km": 55.31,
            "endereco": "Shopping Moda Brasil, Rodovia BR-259, s/n, Km 52, Maria das Graças, Colatina, ES",
        },
        {
            "filial_cod": 5,
            "nome_filial": "Loja São José do Rio Preto",
            "tipo": "LOJA_FISICA",
            "municipio": "São José do Rio Preto",
            "uf": "SP",
            "ibge_cod": 3549805,
            "latitude": -20.8206682,
            "longitude": -49.4180104,
            "estacao_inmet_cod": "A736",
            "estacao_inmet_nome": "ARIRANHA",
            "distancia_km": 69.29,
            "endereco": "Rua Dr. Waldemar Buchala, 201, sala 31, São José do Rio Preto, SP",
        },
        {
            "filial_cod": 6,
            "nome_filial": "Loja Sombrio (Shopping Litoral Sul)",
            "tipo": "LOJA_FISICA",
            "municipio": "Sombrio",
            "uf": "SC",
            "ibge_cod": 4217709,
            "latitude": -29.0878022,
            "longitude": -49.6311111,
            "estacao_inmet_cod": "A867",
            "estacao_inmet_nome": "ARARANGUA",
            "distancia_km": 21.68,
            "endereco": "Shopping Litoral Sul, Rua Lateral da BR-101, Prefeito Santelmo Borba, Sombrio, SC",
        },
    ]
    return branches_meta


def load_to_sqlite(db_path: Path, sidra_rows: list[dict], estacoes: list[dict], daily_clima: list[dict], hourly_clima: list[dict], filiais_geo: list[dict]) -> None:
    """Carrega os dados externos nas tabelas de schema ext_* do banco SQLite."""
    print(f"\nCarregando tabelas externas em {db_path}...")
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")

        # 1. ext_filial_geografia
        conn.execute("DROP TABLE IF EXISTS ext_filial_geografia")
        conn.execute(
            """CREATE TABLE ext_filial_geografia (
                filial_cod INTEGER PRIMARY KEY,
                nome_filial TEXT NOT NULL,
                tipo TEXT NOT NULL,
                municipio TEXT NOT NULL,
                uf TEXT NOT NULL,
                ibge_cod INTEGER NOT NULL,
                latitude REAL,
                longitude REAL,
                estacao_inmet_cod TEXT,
                estacao_inmet_nome TEXT,
                distancia_km REAL,
                endereco TEXT
            )"""
        )
        conn.executemany(
            """INSERT INTO ext_filial_geografia VALUES (
                :filial_cod, :nome_filial, :tipo, :municipio, :uf, :ibge_cod,
                :latitude, :longitude, :estacao_inmet_cod, :estacao_inmet_nome,
                :distancia_km, :endereco
            )""",
            filiais_geo,
        )
        print(f"  [OK] ext_filial_geografia: {len(filiais_geo)} registros")

        # 2. ext_ibge_pmc
        conn.execute("DROP TABLE IF EXISTS ext_ibge_pmc")
        conn.execute(
            """CREATE TABLE ext_ibge_pmc (
                territorio_nivel TEXT NOT NULL,
                territorio_cod INTEGER NOT NULL,
                territorio_nome TEXT NOT NULL,
                atividade TEXT NOT NULL,
                indicador TEXT NOT NULL,
                variavel TEXT NOT NULL,
                ano_mes TEXT NOT NULL,
                valor REAL,
                unidade TEXT,
                simbolo_original TEXT,
                PRIMARY KEY (territorio_cod, indicador, variavel, ano_mes)
            )"""
        )
        conn.executemany(
            """INSERT OR REPLACE INTO ext_ibge_pmc VALUES (
                :territorio_nivel, :territorio_cod, :territorio_nome, :atividade,
                :indicador, :variavel, :ano_mes, :valor, :unidade, :simbolo_original
            )""",
            sidra_rows,
        )
        conn.execute("CREATE INDEX idx_ext_pmc_ano_mes ON ext_ibge_pmc(ano_mes)")
        conn.execute("CREATE INDEX idx_ext_pmc_terr ON ext_ibge_pmc(territorio_cod)")
        print(f"  [OK] ext_ibge_pmc: {len(sidra_rows):,} registros")

        # 3. ext_inmet_estacoes
        conn.execute("DROP TABLE IF EXISTS ext_inmet_estacoes")
        conn.execute(
            """CREATE TABLE ext_inmet_estacoes (
                estacao_cod TEXT PRIMARY KEY,
                estacao_nome TEXT NOT NULL,
                uf TEXT NOT NULL,
                latitude REAL,
                longitude REAL,
                altitude REAL,
                data_fundacao TEXT
            )"""
        )
        conn.executemany(
            """INSERT OR REPLACE INTO ext_inmet_estacoes VALUES (
                :estacao_cod, :estacao_nome, :uf, :latitude, :longitude, :altitude, :data_fundacao
            )""",
            estacoes,
        )
        print(f"  [OK] ext_inmet_estacoes: {len(estacoes)} estacoes")

        # 4. ext_inmet_clima_diario
        conn.execute("DROP TABLE IF EXISTS ext_inmet_clima_diario")
        conn.execute(
            """CREATE TABLE ext_inmet_clima_diario (
                estacao_cod TEXT NOT NULL,
                data TEXT NOT NULL,
                temp_media REAL,
                temp_max REAL,
                temp_min REAL,
                chuva_total_mm REAL,
                umidade_relativa_media REAL,
                vento_velocidade_media REAL,
                leituras_temp INTEGER,
                leituras_chuva INTEGER,
                horas_registradas INTEGER,
                PRIMARY KEY (estacao_cod, data)
            )"""
        )
        conn.executemany(
            """INSERT OR REPLACE INTO ext_inmet_clima_diario VALUES (
                :estacao_cod, :data, :temp_media, :temp_max, :temp_min,
                :chuva_total_mm, :umidade_relativa_media, :vento_velocidade_media,
                :leituras_temp, :leituras_chuva, :horas_registradas
            )""",
            daily_clima,
        )
        conn.execute("CREATE INDEX idx_ext_clima_dia_data ON ext_inmet_clima_diario(data)")
        print(f"  [OK] ext_inmet_clima_diario: {len(daily_clima):,} dias")

        # 5. ext_inmet_clima_horario
        conn.execute("DROP TABLE IF EXISTS ext_inmet_clima_horario")
        conn.execute(
            """CREATE TABLE ext_inmet_clima_horario (
                estacao_cod TEXT NOT NULL,
                data TEXT NOT NULL,
                hora_utc TEXT NOT NULL,
                temp_ar REAL,
                temp_max REAL,
                temp_min REAL,
                precipitacao_mm REAL,
                umidade_relativa REAL,
                vento_velocidade REAL,
                PRIMARY KEY (estacao_cod, data, hora_utc)
            )"""
        )
        conn.executemany(
            """INSERT OR REPLACE INTO ext_inmet_clima_horario VALUES (
                :estacao_cod, :data, :hora_utc, :temp_ar, :temp_max, :temp_min,
                :precipitacao_mm, :umidade_relativa, :vento_velocidade
            )""",
            hourly_clima,
        )
        conn.execute("CREATE INDEX idx_ext_clima_hora_data ON ext_inmet_clima_horario(data)")
        print(f"  [OK] ext_inmet_clima_horario: {len(hourly_clima):,} horas")

        conn.commit()
        print("[OK] Carga de todas as fontes externas concluida com sucesso!")


def main() -> None:
    t0 = time.time()
    db_target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else DEFAULT_DB

    print("=== Pipeline ETL de Fontes Externas (IBGE/SIDRA + INMET + Geografia) ===")
    print(f"Banco alvo: {db_target}")

    sidra_rows = extract_sidra_8882(SIDRA_PATH)
    estacoes, daily_clima, hourly_clima = extract_inmet_weather(INMET_DIR)
    filiais_geo = build_filial_geografia()

    load_to_sqlite(db_target, sidra_rows, estacoes, daily_clima, hourly_clima, filiais_geo)

    print(f"Tempo total de execucao: {time.time() - t0:.1f}s")


if __name__ == "__main__":
    main()
