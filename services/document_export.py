"""Document renderers using only the prepared public article and bounded local raster media."""
from dataclasses import dataclass
from functools import lru_cache
from html import escape
from io import BytesIO
from pathlib import Path
import os
import re
import stat
from time import monotonic
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag
from PIL import Image, UnidentifiedImageError

from services.bibliographic_formatter import safe_reference_url


MEDIA_PREFIXES = ("/media/previews/", "/static/uploads/previews/")
MAX_INPUT = 600_000
MAX_NODES = 12_000
MAX_IMAGES = 40
MAX_IMAGE_BYTES = 5_000_000
MAX_TOTAL_IMAGE_BYTES = 25_000_000
MAX_PIXELS = 16_000_000
MAX_OUTPUT = 20_000_000
MAX_PAGES = 170
FONT_ROOT = Path("/usr/share/fonts/truetype/dejavu")
SAFE_SEGMENT = re.compile(r"[\w.-]{1,160}\Z", re.UNICODE)


class LimitedBuffer(BytesIO):
    def write(self, data):
        if self.tell() + len(data) > MAX_OUTPUT:
            raise ValueError("Размер документа превышает допустимый.")
        return super().write(data)


class Budget:
    def __init__(self):
        self.until = monotonic() + 15
        self.images = 0
        self.input_bytes = 0
        self.encoded_bytes = 0

    def check(self):
        if monotonic() > self.until:
            raise TimeoutError("Не удалось сформировать документ за допустимое время.")

    def image(self, src):
        self.check()
        self.images += 1
        if self.images > MAX_IMAGES:
            raise ValueError("Слишком много изображений для экспорта.")
        data = _local_bytes(src)
        if data is None:
            return None
        self.input_bytes += len(data)
        if self.input_bytes > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError("Объём изображений превышает допустимый.")
        try:
            with Image.open(BytesIO(data), formats=["PNG", "JPEG", "WEBP", "GIF"]) as image:
                width, height = image.size
                if width * height > MAX_PIXELS:
                    return None
                image.thumbnail((1800, 1800))
                transparent = "A" in image.getbands() or "transparency" in image.info
                image = image.convert("RGBA" if transparent else "RGB")
                out = BytesIO()
                if transparent:
                    image.save(out, format="PNG")
                else:
                    image.save(out, format="JPEG", quality=86)
                asset = (out.getvalue(), image.width, image.height)
        except (OSError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
            return None
        self.check()
        if len(asset[0]) > MAX_IMAGE_BYTES:
            return None
        self.encoded_bytes += len(asset[0])
        if self.encoded_bytes > MAX_TOTAL_IMAGE_BYTES:
            raise ValueError("Объём подготовленных изображений превышает допустимый.")
        return asset


def _local_bytes(src):
    # Both names are the actual public preview routes, mapped to UPLOAD_FOLDER in app.py.
    # No join against the full project/static tree, no URL fetch, no following symlinks.
    if not isinstance(src, str) or len(src) > 1024 or any(ord(char) < 32 for char in src):
        return None
    try:
        split = urlsplit(src)
    except ValueError:
        return None
    if split.scheme or split.netloc or split.query or split.fragment:
        return None
    prefix = next((p for p in MEDIA_PREFIXES if split.path.startswith(p)), None)
    if prefix is None:
        return None
    parts = [unquote(part) for part in split.path[len(prefix):].split("/")]
    if not 1 <= len(parts) <= 6 or any(p in (".", "..") or not SAFE_SEGMENT.fullmatch(p) for p in parts):
        return None
    from setting import config
    opened = []
    try:
        opened.append(os.open(config.UPLOAD_FOLDER, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW))
        for part in parts[:-1]:
            opened.append(os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=opened[-1]))
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=opened[-1])
        with os.fdopen(fd, "rb") as file:
            st = os.fstat(file.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_IMAGE_BYTES:
                return None
            data = file.read(MAX_IMAGE_BYTES + 1)
            return data if len(data) <= MAX_IMAGE_BYTES else None
    except OSError:
        return None
    finally:
        for fd in reversed(opened):
            os.close(fd)


@dataclass(frozen=True)
class Piece:
    text: str
    marks: tuple = ()
    href: str | None = None
    ref: int | None = None
    first: bool = False


MARKS = {"strong": "b", "b": "b", "i": "i", "em": "i", "u": "u",
         "s": "s", "sup": "sup", "sub": "sub"}
BLOCKS = {"p", "h2", "h3", "h4", "h5", "pre", "blockquote", "ul", "ol",
          "figure", "figcaption", "table", "img", "div"}


class Content:
    def __init__(self, doc):
        if len(doc.html.encode("utf-8")) > MAX_INPUT:
            raise ValueError("Текст статьи слишком велик для экспорта.")
        self.soup = BeautifulSoup(doc.html, "html.parser")
        if sum(1 for _ in self.soup.descendants) > MAX_NODES:
            raise ValueError("Статья слишком сложна для экспорта.")
        self.notes = {note.citation_key: note.number for note in doc.notes}
        self.anchor_started = set()

    def pieces(self, element, marks=(), href=None):
        if isinstance(element, NavigableString):
            if not type(element).__name__ == "Comment":
                yield Piece(str(element), marks, href)
            return
        if not isinstance(element, Tag) or element.name in {"script", "style", "img", "iframe", "object"}:
            return
        marker = element.get("data-citation-key") if element.name == "sup" else None
        if marker is not None:
            number = self.notes.get(marker)
            if number is not None:
                first = number not in self.anchor_started
                self.anchor_started.add(number)
                yield Piece(f"[{number}]", ("sup",), f"#note_{number}", number, first)
            else:
                yield Piece("[?]")
            return
        if element.name == "br":
            yield Piece("\n", marks, href)
            return
        if element.name in MARKS:
            marks = (*marks, MARKS[element.name])
        if element.name == "a":
            href = safe_reference_url(element.get("href"))
        for child in element.children:
            yield from self.pieces(child, marks, href)


def _figures(node):
    if node.name == "img":
        return [node]
    return node.find_all("img")


def _rows(table):
    rows = table.find_all("tr", recursive=False)
    for section in table.find_all(["thead", "tbody"], recursive=False):
        rows.extend(section.find_all("tr", recursive=False))
    if len(rows) > 160:
        raise ValueError("Слишком много строк таблицы для экспорта.")
    return [row.find_all(["td", "th"], recursive=False) for row in rows]


def _span(cell, name, maximum):
    try:
        return min(maximum, max(1, int(cell.get(name, 1))))
    except (ValueError, TypeError):
        return 1


def _grid(table):
    rows = _rows(table)
    occupied = set()
    placed = []
    cols = 0
    for i, row in enumerate(rows):
        j = 0
        for cell in row:
            while (i, j) in occupied:
                j += 1
            right = j + _span(cell, "colspan", 10)
            bottom = i + _span(cell, "rowspan", len(rows) - i)
            slots = {(ri, ci) for ri in range(i, bottom) for ci in range(j, right)}
            if right > 10 or slots & occupied:
                raise ValueError("Таблица слишком широка или содержит конфликтующие ячейки.")
            occupied.update(slots)
            placed.append((i, j, bottom - 1, right - 1, cell))
            cols = max(cols, right)
            j = right
    return len(rows), cols, placed


def _text_for_note(note):
    return " · ".join(filter(None, (note.reference, note.quote, note.note)))


def _references(doc):
    for entry in doc.bibliography:
        locators = " · ".join(" — ".join(filter(None, (pages, note))) for pages, note in entry.locators)
        yield " · ".join(filter(None, (entry.reference, locators))), entry.url


def _image_label(node):
    label = node.get("alt", "").strip()
    return f"[Изображение недоступно: {label}]" if label else "[Изображение недоступно]"

def render_docx(doc):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.opc.constants import RELATIONSHIP_TYPE as RT
    from docx.shared import Mm, Pt

    budget = Budget()
    content = Content(doc)
    document = Document()
    section = document.sections[0]
    section.page_width, section.page_height = Mm(210), Mm(297)
    section.left_margin = section.right_margin = Mm(21)
    section.top_margin = section.bottom_margin = Mm(18)
    document.styles["Normal"].font.name = "DejaVu Sans"
    document.styles["Normal"].font.size = Pt(11)
    document.core_properties.title = doc.title
    document.core_properties.author = doc.author
    bookmark_id = 0

    def bookmark(paragraph, name):
        nonlocal bookmark_id
        bookmark_id += 1
        for tag in ("w:bookmarkStart", "w:bookmarkEnd"):
            element = OxmlElement(tag)
            element.set(qn("w:id"), str(bookmark_id))
            if tag.endswith("Start"):
                element.set(qn("w:name"), name)
            paragraph._p.append(element)

    def put(paragraph, part):
        if part.first:
            bookmark(paragraph, f"ref_{part.ref}")
        run = paragraph.add_run(part.text)
        if part.href:
            link = OxmlElement("w:hyperlink")
            if part.href.startswith("#"):
                link.set(qn("w:anchor"), part.href[1:])
            else:
                link.set(qn("r:id"), paragraph.part.relate_to(part.href, RT.HYPERLINK, is_external=True))
            paragraph._p.append(link)
            link.append(run._r)
            run.underline = True
        run.bold = "b" in part.marks
        run.italic = "i" in part.marks
        run.underline = bool(part.href) or "u" in part.marks
        run.font.strike = "s" in part.marks
        if "sup" in part.marks:
            run.font.superscript = True
        elif "sub" in part.marks:
            run.font.subscript = True

    def words(p, node):
        for part in content.pieces(node):
            put(p, part)

    def image(node):
        asset = budget.image(node.get("src"))
        if asset:
            raw, width, height = asset
            mm = min(158, width / 4, 178 * width / height)
            document.add_picture(BytesIO(raw), width=Mm(mm))
        else:
            document.add_paragraph(_image_label(node), style="Caption")

    def native_list(node, depth, quote):
        numbering = document.part.numbering_part.element
        abstract_ids = [int(a.get(qn("w:abstractNumId"))) for a in numbering.findall(qn("w:abstractNum"))]
        abstract_id = max(abstract_ids, default=-1) + 1
        abstract = OxmlElement("w:abstractNum")
        abstract.set(qn("w:abstractNumId"), str(abstract_id))
        level = OxmlElement("w:lvl")
        level.set(qn("w:ilvl"), "0")
        for tag, value in (("start", "1"), ("numFmt", "decimal" if node.name == "ol" else "bullet"),
                           ("lvlText", "%1." if node.name == "ol" else "•")):
            child = OxmlElement("w:" + tag)
            child.set(qn("w:val"), value)
            level.append(child)
        ppr = OxmlElement("w:pPr")
        ind = OxmlElement("w:ind")
        ind.set(qn("w:left"), str(360 * min(depth + 1, 8)))
        ind.set(qn("w:hanging"), "240")
        ppr.append(ind)
        level.append(ppr)
        abstract.append(level)
        numbering.insert(len(abstract_ids), abstract)
        return numbering.add_num(abstract_id).numId

    def block(node, depth=0, quote=False):
        budget.check()
        if depth > 16:
            raise ValueError("Разметка статьи слишком глубоко вложена.")
        if isinstance(node, NavigableString):
            if node.strip():
                document.add_paragraph(str(node), style="Quote" if quote else None)
            return
        if not isinstance(node, Tag) or node.name in {"script", "style", "iframe", "object"}:
            return
        tag = node.name
        if tag in ("ul", "ol"):
            num_id = native_list(node, depth, quote)
            for item in node.find_all("li", recursive=False):
                p = document.add_paragraph()
                prop = p._p.get_or_add_pPr().get_or_add_numPr()
                prop.get_or_add_ilvl().val = 0
                prop.get_or_add_numId().val = num_id
                for child in item.children:
                    if isinstance(child, Tag) and child.name in ("ul", "ol"):
                        block(child, depth + 1, quote)
                    else:
                        for part in content.pieces(child):
                            put(p, part)
            return
        if tag == "table":
            rows, cols, placed = _grid(node)
            if rows and cols:
                table = document.add_table(rows=rows, cols=cols)
                table.style = "Table Grid"
                matrix = table._cells
                for i, j, bottom, right, cell in placed:
                    budget.check()
                    target = matrix[i * cols + j]
                    if (bottom, right) != (i, j):
                        target = target.merge(matrix[bottom * cols + right])
                    words(target.paragraphs[0], cell)
            return
        if tag in ("img", "figure"):
            for element in _figures(node):
                image(element)
            if tag == "figure":
                for child in node.find_all("figcaption", recursive=False):
                    block(child, depth + 1, quote)
            return
        if tag == "blockquote" or tag == "div" and node.find(list(BLOCKS), recursive=False):
            for child in node.children:
                block(child, depth + 1, quote or tag == "blockquote")
            return
        if tag in {"h2", "h3", "h4", "h5"}:
            p = document.add_heading(level=int(tag[1]) - 1)
        elif tag == "figcaption":
            p = document.add_paragraph(style="Caption")
        else:
            p = document.add_paragraph(style="Quote" if quote else None)
        words(p, node)
        if tag in {"p", "div"}:
            for element in _figures(node):
                image(element)

    document.add_heading(doc.title, level=0)
    if doc.author:
        document.add_paragraph(doc.author)
    if doc.published_on:
        document.add_paragraph(f"Опубликовано: {doc.published_on:%d.%m.%Y}")
    if cover := getattr(doc, "cover_url", None):
        image(BeautifulSoup("", "html.parser").new_tag("img", src=cover, alt="Обложка"))
    for node in content.soup.children:
        block(node)
    if doc.notes:
        document.add_heading("Научные примечания", level=1)
        for note in doc.notes:
            p = document.add_paragraph()
            bookmark(p, f"note_{note.number}")
            for part in [Piece(f"[{note.number}] ", ("b",)), Piece(_text_for_note(note)),
                         Piece(" К тексту", href=f"#ref_{note.number}")]:
                put(p, part)
            if note.url:
                put(p, Piece(" Цифровая копия", href=safe_reference_url(note.url)))
    if doc.bibliography:
        document.add_heading("Список источников", level=1)
        for reference, url in _references(doc):
            p = document.add_paragraph(reference)
            if url:
                put(p, Piece(" Цифровая копия", href=safe_reference_url(url)))
    document.add_heading("Для цитирования", level=1)
    document.add_paragraph(doc.article_reference)
    put(document.add_paragraph(), Piece(doc.canonical_url, href=safe_reference_url(doc.canonical_url)))
    document.add_paragraph(f"Дата формирования: {doc.generated_on:%d.%m.%Y}")
    budget.check()
    out = LimitedBuffer()
    document.save(out)
    budget.check()
    return out.getvalue()

@lru_cache(maxsize=1)
def _register_pdf_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    names = {"VrnSans": "DejaVuSans.ttf", "VrnBold": "DejaVuSans-Bold.ttf",
             "VrnItalic": "DejaVuSans-Oblique.ttf", "VrnBoldItalic": "DejaVuSans-BoldOblique.ttf"}
    try:
        for name, file in names.items():
            path = FONT_ROOT / file
            if not path.is_file():
                raise OSError("DejaVu Sans font file missing")
            pdfmetrics.registerFont(TTFont(name, str(path)))
        pdfmetrics.registerFontFamily("VrnSans", normal="VrnSans", bold="VrnBold",
                                     italic="VrnItalic", boldItalic="VrnBoldItalic")
    except (OSError, IOError) as error:
        raise RuntimeError("Для PDF нужны шрифты DejaVu Sans.") from error


def render_pdf(doc):
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Image as PDFImage, LongTable, Paragraph, SimpleDocTemplate, TableStyle,
    )

    _register_pdf_fonts()
    budget, content = Budget(), Content(doc)
    out = LimitedBuffer()
    width = A4[0] - 42 * mm - 12
    body = ParagraphStyle("Body", fontName="VrnSans", bulletFontName="VrnSans",
                          fontSize=10.5, leading=15, spaceAfter=6, splitLongWords=True)
    heading = ParagraphStyle("Heading", parent=body, fontName="VrnBold", fontSize=15,
                             leading=19, spaceBefore=11, keepWithNext=True)
    title = ParagraphStyle("Title", parent=heading, fontSize=22, leading=28)
    caption = ParagraphStyle("Caption", parent=body, fontName="VrnItalic", fontSize=9, leading=12)
    cell_style = ParagraphStyle("Cell", parent=body, fontSize=8.5, leading=11, spaceAfter=0)
    story = []

    def xml(part):
        value = escape(part.text, quote=False).replace("\n", "<br/>")
        for tag in dict.fromkeys(part.marks):
            if tag in {"b", "i", "u", "strike", "s", "sup", "sub"}:
                tag = "strike" if tag == "s" else tag
                value = f"<{tag}>{value}</{tag}>"
        if part.href:
            value = f'<a href="{escape(part.href, quote=True)}" color="#25466a">{value}</a>'
        if part.first:
            value = f'<a name="ref_{part.ref}"/>' + value
        return value

    def simple(text, style=body):
        story.append(Paragraph(escape(str(text)), style))

    def words(node):
        return "".join(xml(piece) for piece in content.pieces(node))

    def image(node):
        data = budget.image(node.get("src"))
        if data:
            blob, image_w, image_h = data
            scale = min(width / image_w, 160 * mm / image_h, 0.8)
            picture = PDFImage(BytesIO(blob), width=image_w * scale, height=image_h * scale)
            picture.hAlign = "LEFT"
            story.append(picture)
        else:
            simple(_image_label(node), caption)

    def block(node, depth=0, quote=False):
        budget.check()
        if depth > 16:
            raise ValueError("Разметка статьи слишком глубоко вложена.")
        if isinstance(node, NavigableString):
            if node.strip():
                simple(str(node))
            return
        if not isinstance(node, Tag) or node.name in {"script", "style", "iframe", "object"}:
            return
        tag = node.name
        if tag in {"ul", "ol"}:
            style = ParagraphStyle("List", parent=body, leftIndent=12 * min(depth + 1, 8),
                                   bulletIndent=12 * min(depth, 7), bulletFontName="VrnSans")
            for number, item in enumerate(node.find_all("li", recursive=False), 1):
                inline = "".join(words(child) for child in item.children
                                 if not isinstance(child, Tag) or child.name not in {"ul", "ol"})
                story.append(Paragraph(inline, style, bulletText=f"{number}." if tag == "ol" else "•"))
                for child in item.find_all(["ul", "ol"], recursive=False):
                    block(child, depth + 1, quote)
            return
        if tag == "table":
            rows, cols, placed = _grid(node)
            if rows and cols:
                cells = [["" for _ in range(cols)] for _ in range(rows)]
                props = [("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#aaaaaa")),
                         ("VALIGN", (0, 0), (-1, -1), "TOP")]
                for i, j, bottom, right, cell in placed:
                    raw = words(cell)
                    cells[i][j] = Paragraph(f"<b>{raw}</b>" if cell.name == "th" else raw, cell_style)
                    if (bottom, right) != (i, j):
                        props.append(("SPAN", (j, i), (right, bottom)))
                story.append(LongTable(cells, colWidths=[width / cols] * cols,
                                       splitInRow=1, style=TableStyle(props), hAlign="LEFT"))
            return
        if tag in ("img", "figure"):
            for element in _figures(node):
                image(element)
            if tag == "figure":
                for child in node.find_all("figcaption", recursive=False):
                    block(child, depth + 1, quote)
            return
        if tag == "blockquote" or tag == "div" and node.find(list(BLOCKS), recursive=False):
            for child in node.children:
                block(child, depth + 1, quote or tag == "blockquote")
            return
        if tag in {"h2", "h3", "h4", "h5"}:
            level = int(tag[1])
            style = ParagraphStyle("HeadingLevel", parent=heading, fontSize=17 - level,
                                   leading=21 - level)
        elif tag == "figcaption":
            style = caption
        elif quote:
            style = ParagraphStyle("Quote", parent=body, leftIndent=17, rightIndent=12)
        else:
            style = body
        value = words(node)
        if value.strip():
            story.append(Paragraph(value, style))
        if tag in {"p", "div"}:
            for element in _figures(node):
                image(element)

    simple(doc.title, title)
    if doc.author:
        simple(doc.author)
    if doc.published_on:
        simple(f"Опубликовано: {doc.published_on:%d.%m.%Y}")
    if cover := getattr(doc, "cover_url", None):
        image(BeautifulSoup("", "html.parser").new_tag("img", src=cover, alt="Обложка"))
    for node in content.soup.children:
        block(node)
    if doc.notes:
        simple("Научные примечания", heading)
        for note in doc.notes:
            parts = (f'<a name="note_{note.number}"/>' +
                     xml(Piece(f"[{note.number}] ", ("b",))) + xml(Piece(_text_for_note(note))) +
                     xml(Piece(" К тексту", href=f"#ref_{note.number}")))
            if note.url:
                parts += xml(Piece(" Цифровая копия", href=safe_reference_url(note.url)))
            story.append(Paragraph(parts, body))
    if doc.bibliography:
        simple("Список источников", heading)
        for reference, url in _references(doc):
            story.append(Paragraph(escape(reference) + (xml(Piece(" Цифровая копия",
                                    href=safe_reference_url(url))) if url else ""), body))
    simple("Для цитирования", heading)
    simple(doc.article_reference)
    story.append(Paragraph(xml(Piece(doc.canonical_url, href=safe_reference_url(doc.canonical_url))), body))
    simple(f"Дата формирования: {doc.generated_on:%d.%m.%Y}")

    def page_footer(canvas, template):
        budget.check()
        if template.page > MAX_PAGES:
            raise ValueError("Документ превышает допустимое число страниц.")
        canvas.setFont("VrnSans", 9)
        canvas.drawCentredString(A4[0] / 2, 10 * mm, str(template.page))

    from reportlab.platypus.doctemplate import LayoutError
    try:
        SimpleDocTemplate(out, pagesize=A4, topMargin=18 * mm, bottomMargin=18 * mm,
                          leftMargin=21 * mm, rightMargin=21 * mm,
                          title=doc.title, author=doc.author).build(
            story, onFirstPage=page_footer, onLaterPages=page_footer)
    except LayoutError as error:
        raise ValueError("Сложная таблица не помещается на странице PDF.") from error
    budget.check()
    return out.getvalue()
