#!/usr/bin/env python3
"""Remove exportacoes SQL que nao sao necessarias ao TCC.

O modo padrao apenas mostra o plano. A exclusao permanente exige:
    python scripts/cleanup_sql_exports.py --apply --confirm EXCLUIR
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT / "Dados27-08"
DEFAULT_MANIFEST = ROOT / "database" / "sql_cleanup_manifest.json"

KEEP_CATEGORIES = {
    "empresa_calendario": {
        "EMPRESA", "FILIAL", "MUNICIPIO", "ESTADO", "FERIADO",
    },
    "vendas_movimentos": {
        "MOVIMENTO", "MOVIMENTOITENS", "NOTAFISCAL", "NOTAFISCALITENS",
        "OPERACAOCOMERCIAL", "MOVIMENTOTIPO", "CFOP", "CANALVENDA",
        "PREVENDA", "PREVENDAITENS",
    },
    "produto_sku": {
        "PRODUTO", "CODIGOBARRAS", "MODELO", "GRUPO", "SUBGRUPO",
        "COLECAO", "SUBCOLECAO", "COR", "GRADE", "MARCA", "ARTIGO",
        "UNIDADE", "NCM",
    },
    "estoque": {
        "PRODUTOLOCAL", "LOCALDEPOSITO", "PRODUTOFILIAL", "PRODUTOSALDO",
        "SALDOCODIGOBARRAS", "ESTOQUETERCEIROS", "ESTOQUEMINIMO",
        "FECHAMENTOESTOQUE", "BALANCO", "BALANCOPRODUTO",
    },
    "precos": {
        "CUSTOPRECOVENDA", "PRODUTOCUSTOPRECOVENDA",
        "EMPRESACUSTOPRECOVENDA", "MODELOCUSTOPRECOVENDA",
        "EMPRESAPAUTA", "FILIALPAUTA", "EMPRESAPAUTAREAJUSTE",
        "EMPRESAPAUTAREAJUSTEPRODUTO", "EMPRESAPAUTAREAJUSTEMODELO",
    },
    "producao": {
        "PCPORDEMPRODUCAO", "FICHAPRODUCAO", "MOVIMENTOPRODUCAO",
        "MOVIMENTOPRODUCAOITENS", "SITUACAOOP", "SITUACAOAUXOP",
        "PRODUTOMATERIAPRIMA", "FICHATECNICAITENS", "FICHATECNICACONSUMO",
        "FICHATECNICAMATPRIMA",
    },
}
KEEP_TABLES = frozenset().union(*KEEP_CATEGORIES.values())


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def build_plan(source: Path) -> tuple[list[Path], list[Path], list[Path]]:
    kept: list[Path] = []
    removable: list[Path] = []
    untouched: list[Path] = []
    for path in sorted(source.iterdir(), key=lambda item: item.name.upper()):
        if not path.is_file():
            untouched.append(path)
            continue
        if path.suffix.lower() not in {".sql", ".bat"}:
            untouched.append(path)
            continue
        table = path.stem.upper()
        if path.suffix.lower() == ".sql" and table in KEEP_TABLES and path.stat().st_size > 0:
            kept.append(path)
        else:
            removable.append(path)
    return kept, removable, untouched


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--apply", action="store_true", help="Executa a exclusao permanente")
    parser.add_argument("--confirm", default="", help="Use EXCLUIR junto com --apply")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--show-files", action="store_true", help="Lista cada arquivo removivel")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    source = args.source.resolve()
    if not source.is_dir():
        raise SystemExit(f"Diretorio inexistente: {source}")

    kept, removable, untouched = build_plan(source)
    removable_size = sum(path.stat().st_size for path in removable)
    kept_size = sum(path.stat().st_size for path in kept)
    print(f"Diretorio: {source}")
    print(f"Mantidos: {len(kept)} arquivos ({human_size(kept_size)})")
    print(f"Removiveis: {len(removable)} arquivos ({human_size(removable_size)})")
    print(f"Nao processados: {len(untouched)}")
    if args.show_files:
        for path in removable:
            reason = "vazio" if path.stat().st_size == 0 else "fora do escopo do TCC"
            print(f"  REMOVER  {path.name}  ({reason}, {human_size(path.stat().st_size)})")

    if not args.apply:
        print("Previa concluida; nenhum arquivo foi excluido.")
        return
    if args.confirm != "EXCLUIR":
        raise SystemExit("Para excluir, informe --apply --confirm EXCLUIR")

    manifest = {
        "executado_em": datetime.now().isoformat(timespec="seconds"),
        "diretorio": str(source),
        "mantidos": [path.name for path in kept],
        "excluidos": [
            {"arquivo": path.name, "bytes": path.stat().st_size} for path in removable
        ],
    }
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    for path in removable:
        path.unlink()
    print(f"Exclusao concluida. Manifesto: {args.manifest.resolve()}")


if __name__ == "__main__":
    main()
