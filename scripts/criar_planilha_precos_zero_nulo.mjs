import fs from "node:fs/promises";
import path from "node:path";
import { SpreadsheetFile, Workbook } from "@oai/artifact-tool";


const [csvPath, metadataPath, outputPath, previewDir] = process.argv.slice(2);
if (!csvPath || !metadataPath || !outputPath || !previewDir) {
  throw new Error("Uso: node criar_planilha_precos_zero_nulo.mjs <csv> <metadata> <xlsx> <previews>");
}

const csvText = await fs.readFile(csvPath, "utf8");
const metadata = JSON.parse(await fs.readFile(metadataPath, "utf8"));
const workbook = await Workbook.fromCSV(csvText, { sheetName: "Itens preço zero" });
const detail = workbook.worksheets.getItem("Itens preço zero");
const summary = workbook.worksheets.add("Resumo");
const totalRows = metadata.rowCount + 1;
const lastDetailRow = totalRows;
const fontName = "Aptos";

detail.showGridLines = false;
detail.freezePanes.freezeRows(1);
detail.tabColor = "#C2410C";

// Converte campos numéricos e datas importados do CSV em tipos reais do Excel.
const numericIndexes = [1, 2, 3, 4, 5, 11, 17, 18, 19, 20, 21];
const dateIndexes = [6, 7];
const chunkSize = 1500;
for (let start = 1; start < totalRows; start += chunkSize) {
  const count = Math.min(chunkSize, totalRows - start);
  const range = detail.getRangeByIndexes(start, 0, count, 23);
  const values = range.values;
  for (const row of values) {
    for (const index of numericIndexes) {
      if (row[index] !== null && row[index] !== "") {
        const value = Number(String(row[index]).replace(",", "."));
        row[index] = Number.isFinite(value) ? value : row[index];
      }
    }
    for (const index of dateIndexes) {
      if (row[index]) {
        const parsed = new Date(`${String(row[index]).slice(0, 10)}T00:00:00`);
        if (!Number.isNaN(parsed.getTime())) row[index] = parsed;
      }
    }
  }
  range.values = values;
}

const allDetail = detail.getRange(`A1:W${lastDetailRow}`);
allDetail.format.font = { name: fontName, size: 10 };
allDetail.format.verticalAlignment = "center";
detail.getRange("A1:W1").format = {
  fill: "#9A3412",
  font: { name: fontName, bold: true, color: "#FFFFFF", size: 10 },
  wrapText: true,
  verticalAlignment: "center",
};
detail.getRange("A1:W1").format.rowHeight = 34;
detail.getRange(`G2:H${lastDetailRow}`).format.numberFormat = "yyyy-mm-dd";
detail.getRange(`B2:F${lastDetailRow}`).format.numberFormat = "0";
detail.getRange(`L2:L${lastDetailRow}`).format.numberFormat = "0";
detail.getRange(`R2:R${lastDetailRow}`).format.numberFormat = "0.00";
detail.getRange(`S2:V${lastDetailRow}`).format.numberFormat = "#,##0.00";
detail.getRange(`A2:A${lastDetailRow}`).conditionalFormats.add("containsText", {
  text: "Nulo",
  format: { fill: "#FEE2E2", font: { color: "#991B1B", bold: true } },
});

const table = detail.tables.add(`A1:W${lastDetailRow}`, true, "ItensPrecoZeroNulo");
table.style = "TableStyleMedium2";
table.showBandedRows = true;
table.showFilterButton = true;

const widths = {
  A: 17, B: 14, C: 14, D: 10, E: 9, F: 16, G: 13, H: 16, I: 12,
  J: 21, K: 16, L: 17, M: 34, N: 15, O: 15, P: 14, Q: 11, R: 17,
  S: 16, T: 15, U: 12, V: 15, W: 16,
};
for (const [column, width] of Object.entries(widths)) {
  detail.getRange(`${column}1:${column}${lastDetailRow}`).format.columnWidth = width;
}

summary.showGridLines = false;
summary.tabColor = "#1D4ED8";
summary.freezePanes.freezeRows(4);
summary.mergeCells("A1:H2");
summary.getRange("A1").values = [["Itens com preço zero ou nulo"]];
summary.getRange("A1:H2").format = {
  fill: "#1E3A8A",
  font: { name: fontName, bold: true, color: "#FFFFFF", size: 20 },
  verticalAlignment: "center",
};
summary.mergeCells("A3:H3");
summary.getRange("A3").values = [["Auditoria de preços por filial — registros extraídos diretamente do banco local"]];
summary.getRange("A3:H3").format = {
  fill: "#DBEAFE",
  font: { name: fontName, color: "#1E3A8A", italic: true, size: 11 },
};

summary.getRange("A5:A9").values = [
  ["Total de itens"],
  ["Fora da filial 1"],
  ["Movimentos distintos"],
  ["Produtos distintos"],
  ["Quantidade total"],
];
summary.getRange("B5").formulas = [[`=COUNTA('Itens preço zero'!$B$2:$B$${lastDetailRow})`]];
summary.getRange("B6").formulas = [[`=COUNTIF('Itens preço zero'!$E$2:$E$${lastDetailRow},"<>1")`]];
summary.getRange("B7:B9").values = [[metadata.distinctMovements], [metadata.distinctProducts], [metadata.quantityTotal]];
summary.getRange("D5:D9").values = [
  ["Preço nulo"],
  ["Preço igual a zero"],
  ["Data inicial"],
  ["Data final"],
  ["Filiais encontradas"],
];
summary.getRange("E5").formulas = [[`=COUNTIF('Itens preço zero'!$A$2:$A$${lastDetailRow},"Nulo")`]];
summary.getRange("E6").formulas = [[`=COUNTIF('Itens preço zero'!$A$2:$A$${lastDetailRow},"Zero")`]];
summary.getRange("E7:E9").values = [[metadata.dateMin], [metadata.dateMax], [metadata.branches.length]];

for (const labelRange of ["A5:A9", "D5:D9"]) {
  summary.getRange(labelRange).format = {
    fill: "#E2E8F0",
    font: { name: fontName, bold: true, color: "#334155" },
  };
}
for (const valueRange of ["B5:B9", "E5:E9"]) {
  summary.getRange(valueRange).format = {
    fill: "#F8FAFC",
    font: { name: fontName, bold: true, color: "#0F172A", size: 12 },
  };
}
summary.getRange("A5:B9").format.borders = { preset: "all", style: "thin", color: "#CBD5E1" };
summary.getRange("D5:E9").format.borders = { preset: "all", style: "thin", color: "#CBD5E1" };
summary.getRange("B5:B8").format.numberFormat = "#,##0";
summary.getRange("B9").format.numberFormat = "#,##0.00";
summary.getRange("E5:E6").format.numberFormat = "#,##0";

summary.getRange("A11:D11").values = [["Filial", "Registros", "% do total", "Fora da filial 1"]];
const branchRows = metadata.branches.map(({ branch }) => [branch, null, null, branch === 1 ? "Não" : "Sim"]);
summary.getRangeByIndexes(11, 0, branchRows.length, 4).values = branchRows;
for (let offset = 0; offset < branchRows.length; offset++) {
  const row = 12 + offset;
  summary.getRange(`B${row}`).formulas = [[`=COUNTIF('Itens preço zero'!$E$2:$E$${lastDetailRow},A${row})`]];
  summary.getRange(`C${row}`).formulas = [[`=B${row}/$B$5`]];
}
const branchLastRow = 11 + branchRows.length;
const branchTable = summary.tables.add(`A11:D${branchLastRow}`, true, "ResumoPorFilial");
branchTable.style = "TableStyleMedium2";
summary.getRange(`B12:B${branchLastRow}`).format.numberFormat = "#,##0";
summary.getRange(`C12:C${branchLastRow}`).format.numberFormat = "0.00%";

summary.mergeCells("A20:H20");
summary.getRange("A20").values = [["Critério e rastreabilidade"]];
summary.getRange("A20:H20").format = {
  fill: "#334155",
  font: { name: fontName, bold: true, color: "#FFFFFF" },
};
summary.getRange("A21:B23").values = [
  ["Critério", metadata.predicate],
  ["Fonte", metadata.source],
  ["Observação", "A planilha foi criada porque existem registros fora da filial 1."],
];
summary.mergeCells("B21:H21");
summary.mergeCells("B22:H22");
summary.mergeCells("B23:H23");
summary.getRange("A21:A23").format = {
  fill: "#E2E8F0",
  font: { name: fontName, bold: true, color: "#334155" },
};
summary.getRange("B21:H23").format = {
  fill: "#F8FAFC",
  font: { name: fontName, color: "#0F172A" },
  wrapText: true,
};
summary.getRange("A20:H23").format.borders = { preset: "all", style: "thin", color: "#CBD5E1" };

summary.getRange("A1:H23").format.font.name = fontName;
summary.getRange("A1:A23").format.columnWidth = 23;
summary.getRange("B1:B23").format.columnWidth = 18;
summary.getRange("C1:C23").format.columnWidth = 16;
summary.getRange("D1:D23").format.columnWidth = 23;
summary.getRange("E1:E23").format.columnWidth = 18;
summary.getRange("F1:H23").format.columnWidth = 15;
summary.getRange("A21:H23").format.rowHeight = 28;

const chart = summary.charts.add("bar", [summary.getRange(`A11:A${branchLastRow}`), summary.getRange(`B11:B${branchLastRow}`)]);
chart.title = "Itens com preço zero ou nulo por filial";
chart.titleTextStyle.typeface = fontName;
chart.legend = { position: "bottom", textStyle: { typeface: fontName } };
chart.xAxis = { axisType: "textAxis", textStyle: { typeface: fontName, fontSize: 10 } };
chart.yAxis = { numberFormatCode: "#,##0", numberFormatSourceLinked: false, textStyle: { typeface: fontName } };
chart.setPosition("F5", "M18");

workbook.recalculate();
await fs.mkdir(path.dirname(outputPath), { recursive: true });
await fs.mkdir(previewDir, { recursive: true });

const summaryPreview = await workbook.render({
  sheetName: "Resumo",
  range: "A1:M24",
  autoCrop: "all",
  scale: 1,
  format: "png",
});
await fs.writeFile(path.join(previewDir, "resumo.png"), new Uint8Array(await summaryPreview.arrayBuffer()));

const detailPreview = await workbook.render({
  sheetName: "Itens preço zero",
  range: "A1:W22",
  autoCrop: "all",
  scale: 0.75,
  format: "png",
});
await fs.writeFile(path.join(previewDir, "detalhes.png"), new Uint8Array(await detailPreview.arrayBuffer()));

const inspection = await workbook.inspect({
  kind: "workbook,sheet,table,formula",
  maxChars: 8000,
  tableMaxRows: 5,
  tableMaxCols: 8,
  options: { maxResults: 80 },
});
await fs.writeFile(path.join(previewDir, "inspecao.ndjson"), inspection.ndjson, "utf8");

const errors = await workbook.inspect({
  kind: "match",
  search: "#REF!|#DIV/0!|#VALUE!|#NAME\\?|#N/A",
  maxChars: 4000,
  options: { useRegex: true, maxResults: 100 },
});
await fs.writeFile(path.join(previewDir, "erros.ndjson"), errors.ndjson, "utf8");

const xlsx = await SpreadsheetFile.exportXlsx(workbook);
await xlsx.save(outputPath);
console.log(JSON.stringify({ outputPath, rows: metadata.rowCount, branches: metadata.branches }));
