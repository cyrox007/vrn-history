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
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup, NavigableString, Tag
from PIL import Image, UnidentifiedImageError

from services.bibliographic_formatter import safe_reference_url
from utils.html_sanitizer import EXPORT_ANCHOR_RE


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
    anchor: str | None = None
    image: Tag | None = None


MARKS = {"strong": "b", "b": "b", "i": "i", "em": "i", "u": "u",
         "s": "s", "sup": "sup", "sub": "sub"}
BLOCKS = {"p", "h2", "h3", "h4", "h5", "pre", "blockquote", "ul", "ol",
          "figure", "figcaption", "table", "img", "div"}


IGNORED = {"script", "style", "iframe", "object"}
STRUCTURAL_CHILDREN = {
    "table": {"thead", "tbody", "tr"}, "thead": {"tr"}, "tbody": {"tr"}, "tr": {"td", "th"},
    "ol": {"li"}, "ul": {"li"},
}


class Content:
    def __init__(self, doc):
        if len(doc.html.encode("utf-8")) > MAX_INPUT:
            raise ValueError("Текст статьи слишком велик для экспорта.")
        self.soup = BeautifulSoup(doc.html, "html.parser")
        if sum(1 for _ in self.soup.descendants) > MAX_NODES:
            raise ValueError("Статья слишком сложна для экспорта.")
        self.canonical = safe_reference_url(doc.canonical_url)
        self.notes = {note.citation_key: note.number for note in doc.notes}
        self.anchor_started = set()
        self.legacy_names = {}
        self.legacy_tags = {}
        ignored = set()
        for tag in self.soup.find_all(True):
            children = STRUCTURAL_CHILDREN.get(tag.parent.name)
            if tag.name in IGNORED or id(tag.parent) in ignored or children is not None and tag.name not in children:
                ignored.add(id(tag))
                continue
            if tag.name in {"thead", "tbody", "tr"}:
                continue
            # Separate generated names from the namespaces of scientific notes and metadata.
            for value in (tag.get("id"), tag.get("name") if tag.name == "a" else None):
                if isinstance(value, str) and EXPORT_ANCHOR_RE.fullmatch(value) and value not in self.legacy_names:
                    name = f"html_{len(self.legacy_names) + 1}"
                    self.legacy_names[value] = name
                    self.legacy_tags.setdefault(id(tag), []).append(name)

    def targets(self, tag):
        return (Piece("", anchor=name) for name in self.legacy_tags.get(id(tag), ()))

    def link(self, value):
        if not isinstance(value, str) or not value or len(value) > 2048:
            return None
        if any(ord(char) < 32 or ord(char) == 127 for char in value) or "\\" in value:
            return None
        value = value.strip()
        try:
            parts = urlsplit(value)
            if value.startswith("#"):
                target = self.legacy_names.get(unquote(parts.fragment))
                return "#" + target if target else None
            if parts.scheme or parts.netloc:
                target = safe_reference_url(value)
            elif self.canonical and value and not value.startswith("//"):
                target = safe_reference_url(urljoin(self.canonical, value))
            else:
                return None
            if target and self.canonical:
                dest, current = urlsplit(target), urlsplit(self.canonical)
                if dest.fragment and dest._replace(fragment="") == current._replace(fragment=""):
                    name = self.legacy_names.get(unquote(dest.fragment))
                    return "#" + name if name else None
            return target
        except ValueError:
            return None

    def pieces(self, element, marks=(), href=None, depth=0):
        if depth > 64:
            raise ValueError("Разметка статьи слишком глубоко вложена.")
        if isinstance(element, NavigableString):
            if not type(element).__name__ == "Comment":
                yield Piece(str(element), marks, href)
            return
        if not isinstance(element, Tag) or element.name in IGNORED:
            return
        yield from self.targets(element)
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
        if element.name == "img":
            yield Piece("", href=href, image=element)
            return
        if element.name == "br":
            yield Piece("\n", marks, href)
            return
        if element.name in MARKS:
            marks = (*marks, MARKS[element.name])
        if element.name == "a":
            href = self.link(element.get("href"))
        for child in element.children:
            yield from self.pieces(child, marks, href, depth + 1)

    def groups(self, container):
        # A non-block run stops before each child block; do not flatten structure or
        # rescan descendants for pictures. Each image flows through pieces() once.
        def visible(pieces):
            return any(p.text.strip() or "\n" in p.text or p.anchor or p.image is not None for p in pieces)

        pending = list(self.targets(container))
        for child in container.children:
            if isinstance(child, Tag) and child.name in BLOCKS:
                if visible(pending):
                    yield pending
                pending = []
                yield child
            else:
                pending.extend(self.pieces(child))
        if visible(pending):
            yield pending


def _rows(table):
    rows = []
    for element in table.find_all(["tr", "thead", "tbody"], recursive=False):
        if element.name == "tr":
            rows.append(element)
        else:
            rows.extend(element.find_all("tr", recursive=False))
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

    def put(paragraph, part, width_mm=168):
        if part.anchor:
            bookmark(paragraph, part.anchor)
            return
        if part.first:
            bookmark(paragraph, f"ref_{part.ref}")
        run = paragraph.add_run(part.text)
        if part.image is not None:
            asset = budget.image(part.image.get("src"))
            if asset:
                raw, width, height = asset
                size = min(width_mm, 158, width / 4, 178 * width / height)
                drawing = run.add_picture(BytesIO(raw), width=Mm(size))
                drawing._inline.docPr.set("descr", part.image.get("alt", ""))
            else:
                run.text = _image_label(part.image)
        if part.href:
            link = OxmlElement("w:hyperlink")
            if part.href.startswith("#"):
                link.set(qn("w:anchor"), part.href[1:])
            else:
                link.set(qn("r:id"), paragraph.part.relate_to(part.href, RT.HYPERLINK, is_external=True))
            paragraph._p.append(link)
            link.append(run._r)
        run.bold = "b" in part.marks
        run.italic = "i" in part.marks
        run.underline = bool(part.href) or "u" in part.marks
        run.font.strike = "s" in part.marks
        if "sup" in part.marks:
            run.font.superscript = True
        elif "sub" in part.marks:
            run.font.subscript = True

    def write(paragraph, parts, width_mm):
        for part in parts:
            put(paragraph, part, width_mm)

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

    def block(node, sink, width_mm=168, depth=0, quote=False):
        budget.check()
        if depth > 16:
            raise ValueError("Разметка статьи слишком глубоко вложена.")
        if not isinstance(node, Tag):
            return
        tag = node.name
        quote = quote or tag == "blockquote"
        style = "Caption" if tag == "figcaption" else "Quote" if quote else None
        if tag in {"ul", "ol"}:
            anchors = list(content.targets(node))
            if anchors:
                write(sink.add_paragraph(), anchors, width_mm)
            num_id = native_list(node, depth, quote)
            for item in node.find_all("li", recursive=False):
                p = sink.add_paragraph(style=style)
                prop = p._p.get_or_add_pPr().get_or_add_numPr()
                prop.get_or_add_ilvl().val = 0
                prop.get_or_add_numId().val = num_id
                groups = iter(content.groups(item))
                for index, group in enumerate(groups):
                    if index == 0 and isinstance(group, Tag) and group.name == "p":
                        write(p, content.pieces(group), width_mm)
                    elif isinstance(group, Tag):
                        block(group, sink, width_mm, depth + 1, quote)
                    else:
                        write(p if index == 0 else sink.add_paragraph(style=style), group, width_mm)
            return
        if tag == "table":
            anchors = list(content.targets(node))
            if anchors:
                write(sink.add_paragraph(), anchors, width_mm)
            rows, cols, placed = _grid(node)
            if rows and cols:
                table = sink.add_table(rows=rows, cols=cols)
                table.style = "Table Grid"
                matrix = table._cells
                for i, j, bottom, right, cell in placed:
                    budget.check()
                    target = matrix[i * cols + j]
                    if (bottom, right) != (i, j):
                        target = target.merge(matrix[bottom * cols + right])
                    start = target.paragraphs[0]._p
                    cell_width = max(1, width_mm * (right - j + 1) / cols - 4)
                    block(cell, target, cell_width, depth + 1, quote)
                    if len(target.paragraphs) > 1:
                        start.getparent().remove(start)
            return
        if tag == "img":
            write(sink.add_paragraph(style=style), content.pieces(node), width_mm)
            return
        heading_style = f"Heading {int(tag[1]) - 1}" if tag in {"h2", "h3", "h4", "h5"} else style
        for group in content.groups(node):
            if isinstance(group, Tag):
                block(group, sink, width_mm, depth + 1, quote)
            else:
                write(sink.add_paragraph(style=heading_style), group, width_mm)

    document.add_heading(doc.title, level=0)
    if doc.author:
        document.add_paragraph(doc.author)
    if doc.published_on:
        document.add_paragraph(f"Опубликовано: {doc.published_on:%d.%m.%Y}")
    if cover := getattr(doc, "cover_url", None):
        block(BeautifulSoup("", "html.parser").new_tag("img", src=cover, alt="Обложка"), document)
    block(content.soup, document)
    if doc.notes:
        document.add_heading("Научные примечания", level=1)
        for note in doc.notes:
            p = document.add_paragraph()
            bookmark(p, f"note_{note.number}")
            for part in (Piece(f"[{note.number}] ", ("b",)), Piece(_text_for_note(note))):
                put(p, part)
            if note.number in content.anchor_started:
                put(p, Piece(" К тексту", href=f"#ref_{note.number}"))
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
        if part.anchor:
            return f'<a name="{part.anchor}"/>'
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

    class LinkedImage(PDFImage):
        def __init__(self, *args, href=None, **kwargs):
            super().__init__(*args, **kwargs)
            self.href = href

        def draw(self):
            super().draw()
            rect = (0, 0, self.drawWidth, self.drawHeight)
            if self.href and self.href.startswith("#"):
                self.canv.linkRect("", self.href[1:], rect, relative=1, thickness=0)
            elif self.href:
                self.canv.linkURL(self.href, rect, relative=1, thickness=0)

    def flow(parts, sink, style, available, *, in_cell=False, bullet=None):
        chunks = []

        def flush():
            nonlocal bullet
            value = "".join(chunks)
            if value.strip():
                sink.append(Paragraph(value, style, bulletText=bullet))
                bullet = None
            chunks.clear()

        for piece in parts:
            if piece.image is None:
                chunks.append(xml(piece))
                continue
            if bullet and not "".join(chunks).strip():
                chunks.append("&#160;")
            flush()
            data = budget.image(piece.image.get("src"))
            if data:
                blob, image_w, image_h = data
                scale = min(available / image_w, (82 if in_cell else 160) * mm / image_h, 0.8)
                picture = LinkedImage(BytesIO(blob), width=image_w * scale, height=image_h * scale, href=piece.href)
                picture.hAlign = "LEFT"
                picture.spaceAfter = 5
                sink.append(picture)
            else:
                sink.append(Paragraph(xml(Piece(_image_label(piece.image), href=piece.href)), caption))
        flush()

    def block(node, sink, available=width, depth=0, quote=False, in_cell=False):
        budget.check()
        if depth > 16:
            raise ValueError("Разметка статьи слишком глубоко вложена.")
        if not isinstance(node, Tag):
            return
        tag = node.name
        quote = quote or tag == "blockquote"
        style = cell_style if in_cell else body
        if tag in {"ul", "ol"}:
            flow(content.targets(node), sink, style, available, in_cell=in_cell)
            indent = min(12 * min(depth + 1, 8), available / 3)
            list_style = ParagraphStyle("List", parent=style, leftIndent=indent,
                                        bulletIndent=max(0, indent - 12), bulletFontName="VrnSans")
            for number, item in enumerate(node.find_all("li", recursive=False), 1):
                bullet = f"{number}." if tag == "ol" else "•"
                for index, group in enumerate(content.groups(item)):
                    if index == 0 and isinstance(group, Tag) and group.name == "p":
                        flow(content.pieces(group), sink, list_style, available - indent, in_cell=in_cell, bullet=bullet)
                    elif isinstance(group, Tag):
                        if index == 0:
                            sink.append(Paragraph("&#160;", list_style, bulletText=bullet))
                        block(group, sink, available, depth + 1, quote, in_cell)
                    else:
                        flow(group, sink, list_style, available - indent, in_cell=in_cell,
                             bullet=bullet if index == 0 else None)
            return
        if tag == "table":
            flow(content.targets(node), sink, style, available, in_cell=in_cell)
            rows, cols, placed = _grid(node)
            if rows and cols:
                cells = [["" for _ in range(cols)] for _ in range(rows)]
                props = [("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#aaaaaa")),
                         ("VALIGN", (0, 0), (-1, -1), "TOP"),
                         ("LEFTPADDING", (0, 0), (-1, -1), 3),
                         ("RIGHTPADDING", (0, 0), (-1, -1), 3)]
                for i, j, bottom, right, cell in placed:
                    cell_width = max(1, available * (right - j + 1) / cols - 6)
                    contents = []
                    block(cell, contents, cell_width, depth + 1, quote, True)
                    cells[i][j] = contents or ""
                    if (bottom, right) != (i, j):
                        props.append(("SPAN", (j, i), (right, bottom)))
                sink.append(LongTable(cells, colWidths=[available / cols] * cols,
                                      splitInRow=1, style=TableStyle(props), hAlign="LEFT"))
            return
        if tag in {"h2", "h3", "h4", "h5"} and not in_cell:
            level = int(tag[1])
            style = ParagraphStyle("HeadingLevel", parent=heading, fontSize=17 - level,
                                   leading=21 - level)
        elif tag == "figcaption":
            style = caption
        elif tag == "th":
            style = ParagraphStyle("CellHeader", parent=cell_style, fontName="VrnBold")
        elif quote and not in_cell:
            style = ParagraphStyle("Quote", parent=body, leftIndent=17, rightIndent=12)
        if tag == "img":
            flow(content.pieces(node), sink, style, available, in_cell=in_cell)
            return
        for group in content.groups(node):
            if isinstance(group, Tag):
                block(group, sink, available, depth + 1, quote, in_cell)
            else:
                flow(group, sink, style, available, in_cell=in_cell)

    simple(doc.title, title)
    if doc.author:
        simple(doc.author)
    if doc.published_on:
        simple(f"Опубликовано: {doc.published_on:%d.%m.%Y}")
    if cover := getattr(doc, "cover_url", None):
        block(BeautifulSoup("", "html.parser").new_tag("img", src=cover, alt="Обложка"), story)
    block(content.soup, story)
    if doc.notes:
        simple("Научные примечания", heading)
        for note in doc.notes:
            parts = (f'<a name="note_{note.number}"/>' +
                     xml(Piece(f"[{note.number}] ", ("b",))) + xml(Piece(_text_for_note(note))))
            if note.number in content.anchor_started:
                parts += xml(Piece(" К тексту", href=f"#ref_{note.number}"))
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
