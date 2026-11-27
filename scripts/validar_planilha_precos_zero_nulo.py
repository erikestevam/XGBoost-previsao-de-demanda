import json
import sys
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

from openpyxl import load_workbook


ERROR_TOKENS = ("#REF!", "#DIV/0!", "#VALUE!", "#NAME?", "#N/A")


def main() -> None:
    workbook_path = Path(sys.argv[1])
    workbook = load_workbook(workbook_path, read_only=True, data_only=False)
    assert workbook.sheetnames == ["Itens preço zero", "Resumo"], workbook.sheetnames

    detail = workbook["Itens preço zero"]
    summary = workbook["Resumo"]
    branch_counts: Counter[int] = Counter()
    reason_counts: Counter[str] = Counter()
    error_cells: list[str] = []
    row_count = 0
    column_count = 0
    for row_number, row in enumerate(detail.iter_rows(values_only=True), start=1):
        row_count = row_number
        column_count = max(column_count, len(row))
        if row_number == 1:
            continue
        reason_counts[row[0]] += 1
        branch_counts[row[4]] += 1
        for column_number, value in enumerate(row, start=1):
            if isinstance(value, str) and any(token in value for token in ERROR_TOKENS):
                error_cells.append(f"Itens preço zero!R{row_number}C{column_number}")

    assert row_count == 31_223, row_count
    assert column_count == 23, column_count

    expected_branches = {1: 22876, 2: 2018, 3: 1629, 4: 1184, 5: 2296, 6: 1219}
    assert dict(branch_counts) == expected_branches, branch_counts
    assert dict(reason_counts) == {"Zero": 31_222}, reason_counts

    expected_formulas = {
        "B5": "=COUNTA('Itens preço zero'!$B$2:$B$31223)",
        "B6": "=COUNTIF('Itens preço zero'!$E$2:$E$31223,\"<>1\")",
        "E5": "=COUNTIF('Itens preço zero'!$A$2:$A$31223,\"Nulo\")",
        "E6": "=COUNTIF('Itens preço zero'!$A$2:$A$31223,\"Zero\")",
    }
    for address, formula in expected_formulas.items():
        assert summary[address].value == formula, (address, summary[address].value)
    for row in summary.iter_rows(values_only=True):
        for value in row:
            if isinstance(value, str) and any(token in value for token in ERROR_TOKENS):
                error_cells.append("Resumo")
    assert not error_cells, error_cells[:10]
    workbook.close()

    table_refs: list[str] = []
    with zipfile.ZipFile(workbook_path) as archive:
        for name in archive.namelist():
            if name.startswith("xl/tables/table") and name.endswith(".xml"):
                root = ElementTree.fromstring(archive.read(name))
                table_refs.append(root.attrib.get("ref", ""))
        xml_text = "\n".join(
            archive.read(name).decode("utf-8", errors="ignore")
            for name in archive.namelist()
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml")
        )
        assert not any(token in xml_text for token in ERROR_TOKENS)

    assert "A1:W31223" in table_refs, table_refs
    print(
        json.dumps(
            {
                "file": str(workbook_path.resolve()),
                "sizeBytes": workbook_path.stat().st_size,
                "detailRows": 31_222,
                "detailColumns": 23,
                "branches": dict(branch_counts),
                "reasons": dict(reason_counts),
                "formulaErrors": 0,
                "tableRefs": table_refs,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
