"""Gera âncoras de estoque auditáveis sem alterar a origem SQLite.

Os saldos de PRODUTOLOCAL não possuem data própria no export. Por segurança,
as âncoras saem como candidatas até que o operador confirme que o relatório
representa o fechamento da data informada.
"""
import argparse
from datetime import date, datetime
import json
from pathlib import Path
import sqlite3

from build_xgboost_dataset import collection_rule


ROOT = Path(__file__).resolve().parents[1]


def ro(path: Path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def save(path: Path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def iso(value: str) -> str:
    return date.fromisoformat(value).isoformat()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "database" / "tcc_demanda_15_09.db")
    parser.add_argument("--data-fechamento", required=True, help="AAAA-MM-DD do saldo exportado")
    parser.add_argument("--conhecido-em", default=date.today().isoformat())
    parser.add_argument("--evidencia", required=True, help="Relatório/consulta do ERP que prova a data do saldo")
    parser.add_argument("--confirmar-saldo-fechamento", action="store_true",
                        help="Autoriza marcar as âncoras como válidas após confirmação humana")
    parser.add_argument("--output-root", type=Path, default=ROOT / "output" / "ancoras")
    args = parser.parse_args()

    closing = iso(args.data_fechamento)
    known = iso(args.conhecido_em)
    if known < closing:
        parser.error("--conhecido-em não pode ser anterior ao fechamento")
    if not args.db.is_file():
        parser.error("Banco de origem inexistente")

    output = args.output_root / datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    output.mkdir(parents=True, exist_ok=False)
    with ro(args.db) as db:
        integrity = db.execute("PRAGMA integrity_check").fetchone()[0]
        cutoff = db.execute("SELECT MAX(MOV_DTE) FROM raw_movimento").fetchone()[0]
        if not cutoff:
            raise ValueError("Origem sem data de movimento")
        cutoff = str(cutoff)[:10]
        if closing > cutoff:
            parser.error(f"Fechamento {closing} posterior ao corte SQLite {cutoff}")

        scope = {(row[0], row[1]) for row in db.execute(
            "SELECT empresa_codigo,produto_codigo,colecao_nome FROM dim_produto WHERE registro_atual=1"
        ) if row[2] and collection_rule(row[2])}
        variants = {}
        for emp, pro, pos, name in db.execute(
            "SELECT empresa_codigo,produto_codigo,tamanho_posicao,tamanho_nome FROM dim_variante"
        ):
            if (emp, pro) in scope and name and str(name).strip():
                variants[(emp, pro, pos)] = str(name).strip()

        columns = ",".join(f"PRL_Q{i:02}" for i in range(1, 15))
        rows = list(db.execute(
            f"SELECT PRL_EMP,PRL_PRO,PRL_FIL,PRL_LCD,{columns} FROM raw_produtolocal "
            "WHERE PRL_FIL BETWEEN 2 AND 6"
        ))
        seen, duplicates, anchors = set(), [], []
        for raw in rows:
            emp, pro, filial, local = raw[:4]
            if (emp, pro) not in scope:
                continue
            for pos, qty in enumerate(raw[4:], 1):
                if (emp, pro, pos) not in variants:
                    continue
                key = (emp, pro, filial, local, pos)
                if key in seen:
                    duplicates.append(key)
                    continue
                seen.add(key)
                anchors.append({
                    "empresa": emp, "produto": pro, "filial": filial, "local": local,
                    "posicao": pos, "tamanho": variants[(emp, pro, pos)],
                    "data": closing, "saldo": float(qty or 0), "cobertura_ate": cutoff,
                    "conhecido_em": known, "evidencia": args.evidencia,
                    "movimentos_completos": bool(args.confirmar_saldo_fechamento),
                    "todos_locais_incluidos": bool(args.confirmar_saldo_fechamento),
                    "validado": bool(args.confirmar_saldo_fechamento),
                    "status": "VALIDADA_POR_CONFIRMACAO" if args.confirmar_saldo_fechamento else "CANDIDATA_AGUARDA_CONFIRMACAO"
                })

    report = {
        "origem": str(args.db.resolve()), "integridade_sqlite": integrity,
        "corte_movimentos": cutoff, "data_fechamento": closing, "conhecido_em": known,
        "produtos_escopo": len(scope), "ancoras_geradas": len(anchors),
        "chaves_duplicadas": len(set(duplicates)), "validado": bool(args.confirmar_saldo_fechamento),
        "limite": "O export PRODUTOLOCAL não contém data do saldo. Sem confirmação explícita, nenhuma âncora pode alimentar auditoria ou modelo."
    }
    save(output / "ancoras.json", {"versao": 1, "relatorio": report, "ancoras": anchors})
    save(output / "relatorio.json", report)
    (output / "RELATORIO.md").write_text(
        "# Geração de âncoras de estoque\n\n"
        f"- Integridade SQLite: `{integrity}`\n"
        f"- Corte de movimentos: `{cutoff}`\n"
        f"- Fechamento informado: `{closing}`\n"
        f"- Âncoras geradas: {len(anchors)}\n"
        f"- Chaves duplicadas: {len(set(duplicates))}\n"
        f"- Validadas: {bool(args.confirmar_saldo_fechamento)}\n\n"
        "As âncoras só podem ser incorporadas a `database/validacao_estoque.json` "
        "quando o relatório de saldo tiver data de fechamento e cobertura de todos os locais confirmadas.\n",
        encoding="utf-8"
    )
    print("Resultado:", output)
    print("Âncoras:", len(anchors), "Validadas:", bool(args.confirmar_saldo_fechamento))


if __name__ == "__main__":
    main()
