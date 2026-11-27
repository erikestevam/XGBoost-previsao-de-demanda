from __future__ import annotations

import re
from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "output" / "research" / "report-source.md"
OUTPUT = ROOT / "output" / "research" / "relatorio_xgboost_tcc.docx"

BLUE = "2E74B5"
DARK_BLUE = "1F4D78"
NAVY = "17365D"
PALE_BLUE = "EAF2F8"
LIGHT_GREY = "F2F4F7"
MID_GREY = "667085"
WHITE = "FFFFFF"


def set_cell_shading(cell, fill: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), fill)


def set_cell_margins(cell, top=80, start=120, bottom=80, end=120) -> None:
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for name, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{name}"))
        if node is None:
            node = OxmlElement(f"w:{name}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def set_repeat_table_header(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tbl_header = OxmlElement("w:tblHeader")
    tbl_header.set(qn("w:val"), "true")
    tr_pr.append(tbl_header)


def prevent_row_split(row) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    cant_split = OxmlElement("w:cantSplit")
    tr_pr.append(cant_split)


def add_page_number(paragraph) -> None:
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = paragraph.add_run()
    fld_char1 = OxmlElement("w:fldChar")
    fld_char1.set(qn("w:fldCharType"), "begin")
    instr_text = OxmlElement("w:instrText")
    instr_text.set(qn("xml:space"), "preserve")
    instr_text.text = " PAGE "
    fld_char2 = OxmlElement("w:fldChar")
    fld_char2.set(qn("w:fldCharType"), "end")
    run._r.extend((fld_char1, instr_text, fld_char2))
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor.from_string(MID_GREY)


def add_hyperlink(paragraph, text: str, url: str, bold: bool = False) -> None:
    part = paragraph.part
    rel_id = part.relate_to(url, "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink", is_external=True)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("r:id"), rel_id)
    run = OxmlElement("w:r")
    r_pr = OxmlElement("w:rPr")
    color = OxmlElement("w:color")
    color.set(qn("w:val"), BLUE)
    r_pr.append(color)
    underline = OxmlElement("w:u")
    underline.set(qn("w:val"), "single")
    r_pr.append(underline)
    if bold:
        r_pr.append(OxmlElement("w:b"))
    run.append(r_pr)
    node = OxmlElement("w:t")
    node.text = text
    run.append(node)
    hyperlink.append(run)
    paragraph._p.append(hyperlink)


TOKEN_RE = re.compile(r"(\*\*.+?\*\*|(?<!\*)\*[^*]+?\*(?!\*)|`.+?`|\[[^\]]+\]\(https?://[^)]+\))")


def add_inline(paragraph, text: str) -> None:
    cursor = 0
    for match in TOKEN_RE.finditer(text):
        if match.start() > cursor:
            paragraph.add_run(text[cursor:match.start()])
        token = match.group(0)
        if token.startswith("**"):
            paragraph.add_run(token[2:-2]).bold = True
        elif token.startswith("*"):
            paragraph.add_run(token[1:-1]).italic = True
        elif token.startswith("`"):
            run = paragraph.add_run(token[1:-1])
            run.font.name = "Consolas"
            run.font.size = Pt(9.5)
            run.font.color.rgb = RGBColor.from_string(DARK_BLUE)
        else:
            label, url = re.match(r"\[([^\]]+)\]\((https?://[^)]+)\)", token).groups()
            add_hyperlink(paragraph, label, url)
        cursor = match.end()
    if cursor < len(text):
        paragraph.add_run(text[cursor:])


def set_keep_with_next(paragraph, value=True) -> None:
    paragraph.paragraph_format.keep_with_next = value


def add_callout(doc: Document, title: str, body: str) -> None:
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    table.columns[0].width = Inches(6.35)
    cell = table.cell(0, 0)
    set_cell_shading(cell, PALE_BLUE)
    set_cell_margins(cell, top=140, bottom=140, start=180, end=180)
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(4)
    r = p.add_run(title.upper())
    r.bold = True
    r.font.size = Pt(9)
    r.font.color.rgb = RGBColor.from_string(BLUE)
    p2 = cell.add_paragraph()
    p2.paragraph_format.space_after = Pt(0)
    p2.paragraph_format.line_spacing = 1.08
    add_inline(p2, body)
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def configure_styles(doc: Document) -> None:
    styles = doc.styles
    normal = styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    normal.font.color.rgb = RGBColor(35, 40, 47)
    normal.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.10

    for name, size, color, before, after in (
        ("Title", 25, NAVY, 0, 12),
        ("Heading 1", 16, BLUE, 16, 8),
        ("Heading 2", 13, BLUE, 12, 6),
        ("Heading 3", 11.5, DARK_BLUE, 8, 4),
    ):
        style = styles[name]
        style.font.name = "Calibri"
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor.from_string(color)
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True
        style.paragraph_format.keep_together = True

    if "Report Subtitle" not in styles:
        subtitle = styles.add_style("Report Subtitle", WD_STYLE_TYPE.PARAGRAPH)
    else:
        subtitle = styles["Report Subtitle"]
    subtitle.font.name = "Calibri"
    subtitle.font.size = Pt(13)
    subtitle.font.color.rgb = RGBColor.from_string(MID_GREY)
    subtitle.paragraph_format.space_after = Pt(18)

    if "Small Meta" not in styles:
        meta = styles.add_style("Small Meta", WD_STYLE_TYPE.PARAGRAPH)
    else:
        meta = styles["Small Meta"]
    meta.font.name = "Calibri"
    meta.font.size = Pt(9)
    meta.font.color.rgb = RGBColor.from_string(MID_GREY)
    meta.paragraph_format.space_after = Pt(3)

    for list_style in ("List Bullet", "List Number"):
        s = styles[list_style]
        s.font.name = "Calibri"
        s.font.size = Pt(10.5)
        s.paragraph_format.left_indent = Inches(0.5)
        s.paragraph_format.first_line_indent = Inches(-0.25)
        s.paragraph_format.space_after = Pt(4)
        s.paragraph_format.line_spacing = 1.08

    if "Reference List" not in styles:
        ref = styles.add_style("Reference List", WD_STYLE_TYPE.PARAGRAPH)
    else:
        ref = styles["Reference List"]
    ref.font.name = "Calibri"
    ref.font.size = Pt(9.2)
    ref.paragraph_format.left_indent = Inches(0.5)
    ref.paragraph_format.first_line_indent = Inches(-0.25)
    ref.paragraph_format.space_after = Pt(2)
    ref.paragraph_format.line_spacing = 1.0


def configure_section(section) -> None:
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = Inches(0.85)
    section.bottom_margin = Inches(0.75)
    section.left_margin = Inches(1.0)
    section.right_margin = Inches(1.0)
    section.header_distance = Inches(0.35)
    section.footer_distance = Inches(0.35)

    header = section.header
    p = header.paragraphs[0]
    p.text = "TCC 2  |  XGBoost e previsão de demanda"
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p.runs[0].font.name = "Calibri"
    p.runs[0].font.size = Pt(8.5)
    p.runs[0].font.color.rgb = RGBColor.from_string(MID_GREY)
    add_page_number(section.footer.paragraphs[0])


def add_cover(doc: Document) -> None:
    p = doc.add_paragraph(style="Small Meta")
    p.paragraph_format.space_after = Pt(28)
    r = p.add_run("RELATÓRIO TÉCNICO DE PESQUISA")
    r.bold = True
    r.font.color.rgb = RGBColor.from_string(BLUE)

    p = doc.add_paragraph(style="Title")
    p.paragraph_format.space_after = Pt(8)
    p.add_run("XGBoost para previsão\nde demanda no TCC 2")

    p = doc.add_paragraph(style="Report Subtitle")
    p.add_run("Como usar os dados atuais, estruturar o treinamento e incorporar clima e outros sinais externos sem vazamento temporal")

    accent = doc.add_table(rows=1, cols=1)
    accent.autofit = False
    accent.columns[0].width = Inches(6.35)
    set_cell_shading(accent.cell(0, 0), PALE_BLUE)
    set_cell_margins(accent.cell(0, 0), 160, 190, 160, 190)
    set_repeat_table_header(accent.rows[0])
    p = accent.cell(0, 0).paragraphs[0]
    r = p.add_run("DECISÃO PRINCIPAL")
    r.bold = True
    r.font.size = Pt(9)
    r.font.color.rgb = RGBColor.from_string(BLUE)
    p2 = accent.cell(0, 0).add_paragraph()
    p2.paragraph_format.space_after = Pt(0)
    p2.add_run("Começar em produto–semana ou modelo/cor–semana; corrigir operações e variantes antes do treino; avaliar clima por filial usando apenas informações disponíveis na origem da previsão.")

    doc.add_paragraph().paragraph_format.space_after = Pt(16)
    for label, value in (
        ("Escopo", "modelo, dados internos, clima, validação e implementação"),
        ("Base auditada", "SQLite local — carga disponível em 25/08/2026"),
        ("Período transacional", "abril de 2024 a julho de 2026"),
        ("Data do relatório", "25 de agosto de 2026"),
    ):
        p = doc.add_paragraph(style="Small Meta")
        r = p.add_run(f"{label}: ")
        r.bold = True
        p.add_run(value)

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(28)
    p.paragraph_format.space_after = Pt(0)
    r = p.add_run("Pesquisa orientada à implementação prática do TCC 2")
    r.italic = True
    r.font.size = Pt(9.5)
    r.font.color.rgb = RGBColor.from_string(MID_GREY)
    doc.add_page_break()


def add_toc(doc: Document) -> None:
    p = doc.add_paragraph("Sumário", style="Heading 1")
    p.paragraph_format.space_before = Pt(0)
    p2 = doc.add_paragraph(style="Report Subtitle")
    p2.add_run("Estrutura do relatório e sequência recomendada de leitura")
    entries = [
        ("Abertura", "Resumo executivo"),
        ("1", "O que o XGBoost faz"),
        ("2", "Diagnóstico dos dados atuais"),
        ("3", "Definição do problema de previsão"),
        ("4", "Como usar os dados internos"),
        ("5", "Estratégias de modelagem"),
        ("6", "Validação sem vazamento"),
        ("7", "Dados externos e clima"),
        ("8", "Tabelas e views propostas"),
        ("9", "Plano experimental"),
        ("10", "Roteiro de implementação"),
        ("11–12", "Conclusões e limitações"),
        ("13", "Registro de afirmações e fontes"),
        ("Final", "Referências selecionadas"),
    ]
    table = doc.add_table(rows=8, cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    table.columns[0].width = Inches(3.15)
    table.columns[1].width = Inches(3.15)
    for col, label in enumerate(("Análise e modelagem", "Implementação e evidência")):
        cell = table.cell(0, col)
        set_cell_shading(cell, PALE_BLUE)
        set_cell_margins(cell, top=100, bottom=100, start=150, end=150)
        p3 = cell.paragraphs[0]
        p3.paragraph_format.space_after = Pt(0)
        r = p3.add_run(label.upper())
        r.bold = True
        r.font.size = Pt(8.5)
        r.font.color.rgb = RGBColor.from_string(BLUE)
    set_repeat_table_header(table.rows[0])
    for idx, (number, label) in enumerate(entries):
        row, col = divmod(idx, 2)
        cell = table.cell(row + 1, col)
        set_cell_margins(cell, top=120, bottom=120, start=150, end=150)
        if row % 2 == 0:
            set_cell_shading(cell, LIGHT_GREY)
        p3 = cell.paragraphs[0]
        p3.paragraph_format.space_after = Pt(0)
        r = p3.add_run(f"{number}  ")
        r.bold = True
        r.font.color.rgb = RGBColor.from_string(BLUE)
        p3.add_run(label)
    note = doc.add_paragraph(style="Small Meta")
    note.paragraph_format.space_before = Pt(14)
    note.add_run("As seções 2, 6 e 7 concentram os pontos críticos para a implementação prática.")
    doc.add_page_break()


def clean_table_cell(value: str) -> str:
    return value.strip().replace("**", "").replace("`", "")


def add_table(doc: Document, rows: list[list[str]]) -> None:
    if not rows:
        return
    columns = max(len(r) for r in rows)
    table = doc.add_table(rows=1, cols=columns)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = True

    for i, value in enumerate(rows[0]):
        cell = table.rows[0].cells[i]
        set_cell_shading(cell, LIGHT_GREY)
        set_cell_margins(cell)
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
        p = cell.paragraphs[0]
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.keep_with_next = True
        run = p.add_run(clean_table_cell(value))
        run.bold = True
        run.font.size = Pt(9)
        run.font.color.rgb = RGBColor.from_string(NAVY)
    set_repeat_table_header(table.rows[0])
    prevent_row_split(table.rows[0])

    for source_row in rows[1:]:
        row = table.add_row()
        prevent_row_split(row)
        for i in range(columns):
            cell = row.cells[i]
            set_cell_margins(cell)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
            p = cell.paragraphs[0]
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.02
            p.add_run(clean_table_cell(source_row[i] if i < len(source_row) else "")).font.size = Pt(8.7)
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def parse_source(doc: Document) -> None:
    lines = SOURCE.read_text(encoding="utf-8").splitlines()
    started = False
    in_references = False
    table_rows: list[list[str]] = []

    def flush_table() -> None:
        nonlocal table_rows
        if table_rows:
            add_table(doc, table_rows)
            table_rows = []

    for line in lines:
        stripped = line.strip()
        if stripped == "## Resumo executivo":
            started = True
        if not started:
            continue

        if stripped.startswith("|") and stripped.endswith("|"):
            parts = [part.strip() for part in stripped.strip("|").split("|")]
            if all(re.fullmatch(r":?-{3,}:?", p.replace(" ", "")) for p in parts):
                continue
            table_rows.append(parts)
            continue
        flush_table()

        if not stripped:
            continue
        if stripped.startswith("### "):
            p = doc.add_paragraph(stripped[4:], style="Heading 2")
            set_keep_with_next(p)
        elif stripped.startswith("## "):
            heading_text = stripped[3:]
            if heading_text == "Referências selecionadas":
                in_references = True
            p = doc.add_paragraph(heading_text, style="Heading 1")
            set_keep_with_next(p)
        elif re.match(r"^\d+\. \*\*", stripped):
            match = re.match(r"^(\d+)\.\s+(.*)", stripped)
            number, content = match.groups()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.5)
            p.paragraph_format.first_line_indent = Inches(-0.25)
            p.paragraph_format.space_after = Pt(4)
            p.add_run(f"{number}.  ")
            add_inline(p, content)
        elif re.match(r"^\d+\. ", stripped):
            match = re.match(r"^(\d+)\.\s+(.*)", stripped)
            number, content = match.groups()
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Inches(0.5)
            p.paragraph_format.first_line_indent = Inches(-0.25)
            p.paragraph_format.space_after = Pt(4)
            p.add_run(f"{number}.  ")
            add_inline(p, content)
        elif stripped.startswith("- "):
            p = doc.add_paragraph(style="Reference List" if in_references else "List Bullet")
            add_inline(p, stripped[2:])
        elif stripped.startswith("**") and stripped.endswith("**") and stripped.count("**") == 2:
            heading_text = stripped[2:-2].replace("`", "")
            heading_style = "Heading 3" if heading_text.startswith(("ext_", "vw_")) else "Heading 2"
            p = doc.add_paragraph(heading_text, style=heading_style)
            set_keep_with_next(p)
        else:
            p = doc.add_paragraph()
            add_inline(p, stripped)
    flush_table()


def set_document_properties(doc: Document) -> None:
    props = doc.core_properties
    props.title = "XGBoost para previsão de demanda no TCC 2"
    props.subject = "Pesquisa técnica sobre treinamento, dados internos e clima"
    props.author = "Relatório técnico para o TCC 2"
    props.keywords = "XGBoost, previsão de demanda, varejo, moda, clima, SQLite, TCC"
    props.comments = "Gerado a partir de auditoria do banco local e pesquisa em fontes acadêmicas e oficiais."


def build() -> None:
    doc = Document()
    configure_styles(doc)
    for section in doc.sections:
        configure_section(section)
    set_document_properties(doc)

    add_cover(doc)
    add_toc(doc)
    parse_source(doc)

    for paragraph in doc.paragraphs:
        if paragraph.style.name.startswith("Heading"):
            paragraph.paragraph_format.keep_with_next = True
            paragraph.paragraph_format.widow_control = True
        else:
            paragraph.paragraph_format.widow_control = True

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    doc.save(OUTPUT)
    print(OUTPUT)


if __name__ == "__main__":
    build()
