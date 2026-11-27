"""Executa preparacao, auditoria e treino em uma copia isolada do SQLite."""
import argparse
import importlib.metadata
import json
import sqlite3
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def query(conn, sql):
    cur = conn.execute(sql)
    return [dict(zip([d[0] for d in cur.description], row)) for row in cur]


def audit(db, output):
    with sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True) as c:
        result = {
            "integridade": c.execute("PRAGMA integrity_check").fetchone()[0],
            "colecoes": query(c, "SELECT * FROM cfg_colecao_modelo ORDER BY colecao_nome"),
            "lojas": query(c, "SELECT fi.filial_codigo,COUNT(*) linhas,SUM(d.quantidade_vendida) vendas,SUM(d.quantidade_devolvida) devolucoes,SUM(d.demanda_liquida=0) zeros,MIN(periodo) inicio,MAX(periodo) fim FROM fato_demanda_periodo d JOIN dim_filial fi USING(filial_sk) GROUP BY fi.filial_codigo"),
            "fora_escopo": c.execute("SELECT COUNT(*) FROM fato_demanda_periodo d JOIN dim_produto p USING(produto_sk) LEFT JOIN cfg_colecao_modelo cc ON cc.colecao_nome=p.colecao_nome AND cc.ativa=1 WHERE cc.colecao_nome IS NULL").fetchone()[0],
            "fabrica": c.execute("SELECT COUNT(*) FROM fato_demanda_periodo d JOIN dim_filial fi USING(filial_sk) WHERE fi.filial_codigo=1").fetchone()[0],
            "somas_itens": query(c, "SELECT SUM(quantidade_vendida) vendas,SUM(quantidade_devolvida) devolucoes FROM fato_venda_item"),
            "somas_semanas": query(c, "SELECT SUM(quantidade_vendida) vendas,SUM(quantidade_devolvida) devolucoes FROM fato_demanda_periodo"),
            "divisoes": query(c, "SELECT conjunto,COUNT(*) linhas,MIN(target_periodo) inicio,MAX(target_periodo) fim,SUM(target_demanda_h1=0) zeros,SUM(target_demanda_h1<0) negativos FROM vw_xgb_dataset_h1 GROUP BY conjunto"),
        }
    write_json(output / "auditoria.json", result)
    if result["integridade"] != "ok" or result["fora_escopo"] or result["fabrica"]:
        raise RuntimeError("Auditoria reprovada: integridade, colecoes ou fabrica")
    if {r["filial_codigo"] for r in result["lojas"]} != {2, 3, 4, 5, 6}:
        raise RuntimeError("Faltam dados de alguma das lojas 2 a 6")
    if result["somas_itens"] != result["somas_semanas"]:
        raise RuntimeError("Totais de vendas/devolucoes nao reconciliam")
    if len(result["divisoes"]) != 3:
        raise RuntimeError("Falta alguma divisao temporal")


def run_step(name, command, output):
    print(f"\n{name}", flush=True)
    with (output / f"{name}.log").open("w", encoding="utf-8") as log:
        log.write(repr(command) + "\n")
        log.flush()
        process = subprocess.Popen(command, cwd=ROOT, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True,
                                   encoding="utf-8", errors="replace")
        try:
            for line in process.stdout:
                print(line, end="", flush=True)
                log.write(line)
                log.flush()
            if process.wait() != 0:
                raise RuntimeError(f"Falha em {name}; consulte {name}.log")
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "database/tcc_demanda_01_09.db")
    parser.add_argument("--dry-run", action="store_true", help="Confere ambiente sem criar arquivos")
    parser.add_argument("--n-estimators", type=int, default=500)
    parser.add_argument("--n-jobs", type=int, default=4)
    args = parser.parse_args()
    source = args.db.resolve()
    if not source.is_file():
        parser.error(f"Banco inexistente: {source}")
    if args.n_estimators < 1 or args.n_jobs < 1:
        parser.error("Use valores positivos para arvores e processos")
    try:
        versions = {p: importlib.metadata.version(p) for p in ("pandas", "numpy", "xgboost", "scikit-learn")}
    except importlib.metadata.PackageNotFoundError as exc:
        parser.error(f"Pacote ausente: {exc.name}. Execute EXECUTAR_XGBOOST.ps1 -SomenteVerificar para instalar o ambiente do projeto.")
    print("Python:", sys.executable)
    print("Versoes:", versions)
    print("Origem:", source)
    if args.dry_run:
        print("Ambiente conferido. Nenhum treinamento executado.")
        return
    output = ROOT / "output/execucoes" / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    output.mkdir(parents=True, exist_ok=False)
    db = output / "experimento.db"
    status = {"status": "EM_EXECUCAO", "python": sys.version, "versoes": versions,
              "origem": str(source), "banco_execucao": str(db),
              "parametros": {"n_estimators": args.n_estimators, "n_jobs": args.n_jobs},
              "escopo": "Fitness >=2023; Verao >=22-23; lojas 2,3,4,5,6"}
    try:
        print("Copiando banco pelo mecanismo de backup SQLite...", flush=True)
        with sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True) as src, sqlite3.connect(db) as dst:
            src.backup(dst)
        # Previsoes antigas ficam preservadas no banco de origem, fora desta execucao.
        with sqlite3.connect(db) as c:
            c.execute("DELETE FROM ml_previsao")
            c.execute("UPDATE cfg_experimento SET ativo=0")
        base = [sys.executable, "-X", "utf8", "-u"]
        run_step("01_preparacao", base + [str(ROOT / "scripts/build_xgboost_dataset.py"), "--db", str(db), "--replace", "--no-backup"], output)
        print("Auditando colecoes, lojas e totais...", flush=True)
        audit(db, output)
        run_step("02_treinamento", base + [str(ROOT / "scripts/train_xgboost.py"), "--db", str(db), "--output-dir", str(output), "--n-estimators", str(args.n_estimators), "--n-jobs", str(args.n_jobs)], output)
        with sqlite3.connect(db) as c:
            summary = query(c, "SELECT fi.filial_codigo,origem_previsao,COUNT(*) linhas,MIN(periodo_previsto) inicio,MAX(periodo_previsto) fim,SUM(demanda_prevista) previsto,SUM(demanda_observada) observado,AVG(erro_absoluto) mae FROM ml_previsao m JOIN dim_filial fi USING(filial_sk) GROUP BY fi.filial_codigo,origem_previsao")
        write_json(output / "previsoes_por_loja.json", summary)
        status["status"] = "CONCLUIDO"
    except Exception as exc:
        status.update(status="ERRO", erro=str(exc))
        print("ERRO:", exc, flush=True)
    finally:
        write_json(output / "execucao.json", status)
        # Somente relatorios leves: nunca empacotar banco, modelos ou dados brutos.
        names = ["execucao.json", "auditoria.json", "metrics.json", "feature_importance.csv",
                 "previsoes_por_loja.json", "01_preparacao.log", "02_treinamento.log"]
        archive = output / "resultados_para_enviar.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            for name in names:
                if (output / name).is_file():
                    z.write(output / name, name)
        print("Envie este arquivo:", archive, flush=True)
    if status["status"] != "CONCLUIDO":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
