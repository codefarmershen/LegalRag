
import re
import io
import logging
from html.parser import HTMLParser
from docx import Document
from docx.shared import Pt, Cm, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

logger = logging.getLogger(__name__)

FONT_BODY = "Microsoft YaHei"
FONT_TITLE = "Microsoft YaHei"


def _add_border(cell, **kwargs):
    tc = cell._tc
    tcPr = tc.get_or_add_tcPr()
    tcBorders = OxmlElement('w:tcBorders')
    for edge, val in kwargs.items():
        el = OxmlElement(f'w:{edge}')
        el.set(qn('w:val'), val.get('val', 'single'))
        el.set(qn('w:sz'), val.get('sz', '4'))
        el.set(qn('w:color'), val.get('color', '999999'))
        el.set(qn('w:space'), '0')
        tcBorders.append(el)
    tcPr.append(tcBorders)


def _add_inline_runs(paragraph, el):
    """递归处理内联元素，添加带格式的 run"""
    for child in el:
        if isinstance(child, str):
            paragraph.add_run(child)
        elif child.tag == 'strong' or child.tag == 'b':
            run = paragraph.add_run(child.text or '')
            run.bold = True
            _add_inline_runs(paragraph, child)
            if child.tail:
                paragraph.add_run(child.tail)
        elif child.tag == 'em' or child.tag == 'i':
            run = paragraph.add_run(child.text or '')
            run.italic = True
            _add_inline_runs(paragraph, child)
            if child.tail:
                paragraph.add_run(child.tail)
        elif child.tag == 'code':
            run = paragraph.add_run(child.text or '')
            run.font.name = 'Consolas'
            run.font.size = Pt(12)
            run.font.color.rgb = RGBColor(0xC7, 0x25, 0x4E)
            if child.tail:
                paragraph.add_run(child.tail)
        else:
            if child.text:
                paragraph.add_run(child.text)
            _add_inline_runs(paragraph, child)
            if child.tail:
                paragraph.add_run(child.tail)


def _build_table(doc, table_el):
    rows = table_el.findall('.//tr')
    if not rows:
        return
    first_row_cells = rows[0].findall('.//th') or rows[0].findall('.//td')
    n_cols = len(first_row_cells)
    if n_cols == 0:
        return

    table = doc.add_table(rows=len(rows), cols=n_cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    for i, tr in enumerate(rows):
        cells = tr.findall('.//th') or tr.findall('.//td')
        for j, td in enumerate(cells):
            if j >= n_cols:
                break
            cell = table.cell(i, j)
            cell.text = ''
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _add_inline_runs(p, td)

            for run in p.runs:
                run.font.size = Pt(12)
                run.font.name = FONT_BODY
                run.element.rPr.rFonts.set(qn('w:eastAsia'), FONT_BODY)

            if i == 0:
                for run in p.runs:
                    run.bold = True
                shading = OxmlElement('w:shd')
                shading.set(qn('w:val'), 'clear')
                shading.set(qn('w:fill'), 'F0F0F0')
                cell._tc.get_or_add_tcPr().append(shading)

    border_args = {
        'top': {'val': 'single', 'sz': '4', 'color': '999999'},
        'bottom': {'val': 'single', 'sz': '4', 'color': '999999'},
        'start': {'val': 'single', 'sz': '4', 'color': '999999'},
        'end': {'val': 'single', 'sz': '4', 'color': '999999'},
    }
    for row in table.rows:
        for cell in row.cells:
            _add_border(cell, **border_args)


class _HTMLToDocx(HTMLParser):
    def __init__(self, doc):
        super().__init__()
        self.doc = doc
        self.current_para = None
        self.current_element = None
        self.list_counter = 0
        self.in_table = False
        self.table_rows = []
        self.current_row = None
        self.current_cell = None
        self.cell_content = []

    def handle_starttag(self, tag, attrs):
        if tag in ('h1', 'h2', 'h3', 'h4'):
            self.current_para = self.doc.add_paragraph()
            level = int(tag[1])
            if level <= 2:
                self.current_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
            self.current_para.style = self.doc.styles[f'Heading {level}']
            self.current_element = tag
        elif tag == 'p':
            self.current_para = self.doc.add_paragraph()
            self.current_para.paragraph_format.first_line_indent = Cm(0.75)
            self.current_element = tag
        elif tag in ('ul', 'ol'):
            self.list_counter = 0
        elif tag == 'li':
            self.list_counter += 1
            self.current_para = self.doc.add_paragraph()
            self.current_para.paragraph_format.left_indent = Cm(1)
            self.current_element = tag
        elif tag == 'blockquote':
            self.current_para = self.doc.add_paragraph()
            self.current_para.paragraph_format.left_indent = Cm(1.5)
            self.current_element = tag
        elif tag == 'hr':
            p = self.doc.add_paragraph()
            p.paragraph_format.space_before = Pt(6)
            p.paragraph_format.space_after = Pt(6)
            run = p.add_run('─' * 50)
            run.font.color.rgb = RGBColor(0xCC, 0xCC, 0xCC)
            run.font.size = Pt(10)
        elif tag == 'table':
            self.in_table = True
            self.table_rows = []
            self.current_row = None
        elif tag == 'tr':
            self.current_row = []
        elif tag in ('td', 'th'):
            self.current_cell = []
        elif tag in ('strong', 'b'):
            if self.current_para is not None:
                run = self.current_para.add_run('')
                run.bold = True
        elif tag in ('em', 'i'):
            if self.current_para is not None:
                run = self.current_para.add_run('')
                run.italic = True
        elif tag == 'code':
            if self.current_para is not None:
                run = self.current_para.add_run('')
                run.font.name = 'Consolas'
                run.font.size = Pt(12)

    def handle_endtag(self, tag):
        if tag in ('h1', 'h2', 'h3', 'h4', 'p', 'li', 'blockquote'):
            if self.current_para:
                for run in self.current_para.runs:
                    if not run.font.name:
                        run.font.name = FONT_BODY
                    if not run.font.size:
                        run.font.size = Pt(14)
                    run.element.rPr.rFonts.set(qn('w:eastAsia'), FONT_BODY)
            self.current_para = None
            self.current_element = None
        elif tag in ('ul', 'ol'):
            self.list_counter = 0
        elif tag == 'table':
            if self.table_rows:
                _build_table_from_rows(self.doc, self.table_rows)
            self.in_table = False
            self.table_rows = []
        elif tag == 'tr':
            if self.current_row is not None:
                self.table_rows.append(self.current_row)
            self.current_row = None
        elif tag in ('td', 'th'):
            text = ''.join(self.cell_content).strip() if self.cell_content else ''
            if self.current_row is not None:
                self.current_row.append(text)
            self.cell_content = []

    def handle_data(self, data):
        if self.in_table:
            if self.current_cell is not None:
                self.cell_content.append(data)
            return

        if self.current_para is None:
            return

        if self.list_counter > 0 and self.current_element == 'li':
            if len(self.current_para.runs) == 0:
                data = f"{self.list_counter}. {data}"

        if self.current_para.runs:
            last_run = self.current_para.runs[-1]
            if last_run.bold or last_run.italic or last_run.font.name == 'Consolas':
                last_run.text += data
                return

        run = self.current_para.add_run(data)


def _build_table_from_rows(doc, rows):
    if not rows or not rows[0]:
        return
    n_cols = len(rows[0])
    table = doc.add_table(rows=len(rows), cols=n_cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    for i, row_data in enumerate(rows):
        for j, cell_text in enumerate(row_data):
            if j >= n_cols:
                break
            cell = table.cell(i, j)
            cell.text = ''
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run(cell_text)
            run.font.size = Pt(12)
            run.font.name = FONT_BODY
            run.element.rPr.rFonts.set(qn('w:eastAsia'), FONT_BODY)

            if i == 0:
                run.bold = True
                shading = OxmlElement('w:shd')
                shading.set(qn('w:val'), 'clear')
                shading.set(qn('w:fill'), 'F0F0F0')
                cell._tc.get_or_add_tcPr().append(shading)

    border_args = {
        'top': {'val': 'single', 'sz': '4', 'color': '999999'},
        'bottom': {'val': 'single', 'sz': '4', 'color': '999999'},
        'start': {'val': 'single', 'sz': '4', 'color': '999999'},
        'end': {'val': 'single', 'sz': '4', 'color': '999999'},
    }
    for row in table.rows:
        for cell in row.cells:
            _add_border(cell, **border_args)


def markdown_to_docx(markdown_text, title="文档"):
    """将 Markdown 文本转换为 .docx 文件的字节流（内存中完成，无磁盘 IO）"""
    import markdown as md_lib

    doc = Document()

    style = doc.styles['Normal']
    style.font.name = FONT_BODY
    style.font.size = Pt(14)
    style.paragraph_format.line_spacing = 1.5
    style.element.rPr.rFonts.set(qn('w:eastAsia'), FONT_BODY)

    for level in range(1, 5):
        hs = doc.styles[f'Heading {level}']
        hs.font.name = FONT_TITLE
        hs.font.color.rgb = RGBColor(0x11, 0x11, 0x11)
        hs.element.rPr.rFonts.set(qn('w:eastAsia'), FONT_TITLE)

    for section in doc.sections:
        section.top_margin = Cm(2.54)
        section.bottom_margin = Cm(2.54)
        section.left_margin = Cm(3.18)
        section.right_margin = Cm(3.18)

    html_content = md_lib.markdown(
        markdown_text,
        extensions=['tables', 'fenced_code', 'nl2br']
    )

    parser = _HTMLToDocx(doc)
    parser.feed(html_content)

    buf = io.BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf
