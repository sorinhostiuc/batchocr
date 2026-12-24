"""
Writer DOCX pe 4 niveluri de fidelitate:
  0 plain      – text curgător, paragrafe pe linie goală
  1 lists      – + detectare liste bullet/numerotate
  2 sizes      – + stiluri heading bazate pe mărime medie de font
  3 high-fi    – încearcă pdf2docx (PDF-uri cu layer text); fallback la nivel 2

KEY: toate writerele aplică la final `_nuclear_xml_fix(dest)` — rescrie XML-ul
brut al DOCX-ului ca să forțeze Times New Roman + negru pe FIECARE rFonts/color,
eliminând toate theme references care ar resolva la Calibri / albastru.
"""

from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
from html.parser import HTMLParser
import html as html_module
import re
from pathlib import Path
from typing import Iterable
from .markdown_tables import split_markdown_row

# ---------------------------------------------------------------------------
# Constante & patterns
# ---------------------------------------------------------------------------

LEVEL_PLAIN = 0
LEVEL_LISTS = 1
LEVEL_SIZES = 2
LEVEL_HIGH_FI = 3
PAGE_BREAK_HEIGHT = -2.0

FONT = "Times New Roman"
BODY_SPACE_AFTER_PT = 6


@dataclass
class DocTableCell:
    text: str = ""
    rowspan: int = 1
    colspan: int = 1
    header: bool = False


@dataclass
class DocBlock:
    kind: str
    text: str = ""
    rows: list[list[str]] | None = None
    table: list[list[DocTableCell]] | None = None
    style: str | None = None
    list_kind: str = ""

_PARA_SEP = re.compile(r"\n\s*\n")
# Bullet markers: only explicit glyphs, not "e/E" or "-" which are common in Romanian.
_BULLET_RE = re.compile(r"^\s*([•●◆○·*+])\s+(.+)$")
_NUMBER_RE = re.compile(
    r"^\s*(?:\d+[.)]|[a-zA-Z][.)]|\([a-zA-Z]\)|[IVXLCMivxlcm]+[.)])\s+(.+)$"
)
_MARKDOWN_TABLE_SEPARATOR_RE = re.compile(
    r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$"
)
_HTML_TABLE_RE = re.compile(r"<table\b[^>]*>.*?</table\s*>", re.IGNORECASE | re.DOTALL)
_MARKDOWN_INLINE_RE = re.compile(
    r"(?<!\w)(\*\*\*|___|\*\*|__|\*|_)(\S(?:[^\n]*?\S)?)\1(?!\w)"
)
_INLINE_HTML_TAG_RE = re.compile(
    r"</?(?:b|strong|i|em|u|span)\b[^>]*>",
    re.IGNORECASE,
)
_SUPPORTED_HTML_TAG_RE = re.compile(
    r"</?(?:a|b|strong|i|em|u|span|font|br|p|div|h[1-6]|tr|td|th|table|thead|tbody|tfoot|pre|ul|ol|li|caption|section|article)\b[^>]*>",
    re.IGNORECASE,
)

# Artefactul „e"/„E"/„+" la început de bullet — acceptă și formă fără spațiu
# („e" singur, „+" singur). Curăță cazuri tip „- e Item" sau „- + Item" care apar
# după detectarea dublă a markerelor.
_OCR_BULLET_ARTIFACT = re.compile(r"^\s*(?:[eE]|\+)(?:\s+|$)")


def _strip_bullet_artifact(content: str) -> str:
    return _OCR_BULLET_ARTIFACT.sub("", content).strip()


# Spargere bullets inline topiți: „intro: e A; + B; e C" (Tesseract alternează markeri)
_SENTENCE_SPLIT_RE = re.compile(
    r"(?:(?<=[;:.,])\s+|\s+(?=[•●◆○·*\-+]\s)|\s+(?=[eE]\s+[A-ZĂÂÎȘȚ])|\s+(?=\+\s+[A-ZĂÂÎȘȚa-zăâîșț]))"
)
_INLINE_BULLET_ITEM_RE = re.compile(
    r"^\s*([•●◆○·*+])\s+(.+)$", re.DOTALL
)


def _try_split_inline_bullets(text: str) -> tuple[str | None, list[str]] | None:
    parts = _SENTENCE_SPLIT_RE.split(text)
    # Minim 2 părți pentru a avea ≥2 bullets (ex.: „e X, + Y" — 2 parți, 2 items).
    if len(parts) < 2:
        return None

    items: list[str] = []
    intro_chunks: list[str] = []

    for p in parts:
        m = _INLINE_BULLET_ITEM_RE.match(p)
        if m:
            content = m.group(2).strip()
            content = _strip_bullet_artifact(content)
            if content:
                items.append(content)
        elif p.strip():
            intro_chunks.append(p.strip())

    if len(items) < 2:
        return None

    upper_count = sum(1 for it in items if it and it[0].isupper())
    if upper_count < max(2, (len(items) * 3) // 4):
        return None

    intro = " ".join(intro_chunks).strip() or None
    return (intro, items)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_WHITESPACE_RE = re.compile(r"[ \t]+")


def _tidy(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", html_module.unescape(str(text or ""))).strip()


def _clean_rfonts_in_place(rfonts) -> None:
    """Șterge theme attrs (case-insensitive, include `cstheme`/`hint`) și setează
    ascii/hAnsi/cs/eastAsia la Times New Roman — fără a muta elementul.
    CRITIC: schema OOXML cere rFonts ÎNAINTE de color în w:rPr. Remove+append
    sparge ordinea → Word ignoră rFonts. De aceea modificăm in-place."""
    from docx.oxml.ns import qn
    for attr_key in list(rfonts.attrib.keys()):
        local = attr_key.split("}")[-1].lower()
        if local.endswith("theme") or local == "hint":
            del rfonts.attrib[attr_key]
    for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
        rfonts.set(qn(f"w:{attr}"), FONT)


def _clean_color_in_place(color_el) -> None:
    from docx.oxml.ns import qn
    for attr_key in list(color_el.attrib.keys()):
        local = attr_key.split("}")[-1].lower()
        if local.startswith("theme"):
            del color_el.attrib[attr_key]
    color_el.set(qn("w:val"), "000000")


def _configure_document(doc, lang_code: str = "ro-RO") -> None:
    """Forțează la nivel de stil: TNR + negru + justify + line spacing 1.0.
    Folosim setterii python-docx (respectă poziția schematică în w:rPr), apoi
    curățăm theme attrs pe loc.
    """
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    def _configure_style(style, *, set_lang: bool = False):
        try:
            pf = style.paragraph_format
            pf.space_before = Pt(0)
            pf.space_after = Pt(BODY_SPACE_AFTER_PT)
            pf.line_spacing = 1.0
            pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        except AttributeError:
            pass

        style.font.name = FONT
        style.font.color.rgb = RGBColor(0, 0, 0)

        rpr = style.element.get_or_add_rPr()
        rfonts = rpr.find(qn("w:rFonts"))
        if rfonts is not None:
            _clean_rfonts_in_place(rfonts)
        color_el = rpr.find(qn("w:color"))
        if color_el is not None:
            _clean_color_in_place(color_el)

        if set_lang:
            for existing in rpr.findall(qn("w:lang")):
                rpr.remove(existing)
            lang = OxmlElement("w:lang")
            lang.set(qn("w:val"), lang_code)
            rpr.append(lang)

    _configure_style(doc.styles["Normal"], set_lang=True)

    for style_name in (
        "Heading 1", "Heading 2", "Heading 3", "Heading 4",
        "List Bullet", "List Number",
    ):
        try:
            _configure_style(doc.styles[style_name])
        except KeyError:
            pass

    # docDefaults
    styles_element = doc.styles.element
    docdef = styles_element.find(qn("w:docDefaults"))
    if docdef is None:
        docdef = OxmlElement("w:docDefaults")
        styles_element.insert(0, docdef)
    rprdef = docdef.find(qn("w:rPrDefault"))
    if rprdef is None:
        rprdef = OxmlElement("w:rPrDefault")
        docdef.insert(0, rprdef)
    rpr_d = rprdef.find(qn("w:rPr"))
    if rpr_d is None:
        rpr_d = OxmlElement("w:rPr")
        rprdef.append(rpr_d)

    rfonts_d = rpr_d.find(qn("w:rFonts"))
    if rfonts_d is None:
        rfonts_d = OxmlElement("w:rFonts")
        rpr_d.insert(0, rfonts_d)
    _clean_rfonts_in_place(rfonts_d)

    color_d = rpr_d.find(qn("w:color"))
    if color_d is None:
        color_d = OxmlElement("w:color")
        rfonts_d.addnext(color_d)
    _clean_color_in_place(color_d)


def _detect_list_item(line: str) -> tuple[str | None, str]:
    m = _BULLET_RE.match(line)
    if m:
        return ("bullet", _strip_bullet_artifact(m.group(2)))
    m = _NUMBER_RE.match(line)
    if m:
        return ("number", _strip_bullet_artifact(m.group(1)))
    return (None, line)


def _force_run_formatting(run) -> None:
    """Aplică TNR + negru pe un run, păstrând ordinea schematică OOXML."""
    from docx.shared import RGBColor
    from docx.oxml.ns import qn

    run.font.name = FONT
    run.font.color.rgb = RGBColor(0, 0, 0)

    rpr = run._element.rPr
    if rpr is None:
        return
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is not None:
        _clean_rfonts_in_place(rfonts)
    color_el = rpr.find(qn("w:color"))
    if color_el is not None:
        _clean_color_in_place(color_el)


class _InlineHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = [{"bold": False, "italic": False, "underline": False}]
        self.runs: list[tuple[str, dict]] = []

    def handle_starttag(self, tag, attrs):
        cur = dict(self.stack[-1])
        tag = str(tag or "").lower()
        attrs = dict(attrs or [])
        style = str(attrs.get("style", "") or "").lower().replace(" ", "")
        if tag in ("b", "strong") or "font-weight:bold" in style or "font-weight:700" in style:
            cur["bold"] = True
        if tag in ("i", "em") or "font-style:italic" in style:
            cur["italic"] = True
        if tag == "u" or "text-decoration:underline" in style:
            cur["underline"] = True
        if tag == "br":
            self.runs.append(("\n", dict(cur)))
            return
        self.stack.append(cur)

    def handle_endtag(self, tag):
        if str(tag or "").lower() != "br" and len(self.stack) > 1:
            self.stack.pop()

    def handle_data(self, data):
        if data:
            self.runs.append((data, dict(self.stack[-1])))


def _inline_runs_from_markdown(text: str) -> list[tuple[str, dict]]:
    raw = html_module.unescape(str(text or ""))
    runs: list[tuple[str, dict]] = []
    pos = 0
    for match in _MARKDOWN_INLINE_RE.finditer(raw):
        if match.start() > pos:
            runs.append((raw[pos:match.start()], {}))
        marker = match.group(1)
        content = match.group(2)
        fmt = {
            "bold": marker in ("**", "__", "***", "___"),
            "italic": marker in ("*", "_", "***", "___"),
        }
        runs.append((content, fmt))
        pos = match.end()
    if pos < len(raw):
        runs.append((raw[pos:], {}))
    return runs or [(raw, {})]


def _merge_inline_fmt(base: dict, extra: dict) -> dict:
    return {
        "bold": bool(base.get("bold") or extra.get("bold")),
        "italic": bool(base.get("italic") or extra.get("italic")),
        "underline": bool(base.get("underline") or extra.get("underline")),
    }


def _inline_runs_from_text(text: str) -> list[tuple[str, dict]]:
    raw = str(text or "")
    if re.search(r"</?(?:b|strong|i|em|u|span|br)\b", raw, flags=re.IGNORECASE):
        parser = _InlineHTMLParser()
        try:
            parser.feed(raw)
            parser.close()
            parsed = parser.runs
        except Exception:
            parsed = []
        if parsed:
            runs: list[tuple[str, dict]] = []
            for run_text, html_fmt in parsed:
                for md_text, md_fmt in _inline_runs_from_markdown(run_text):
                    runs.append((md_text, _merge_inline_fmt(html_fmt, md_fmt)))
            return runs
    return _inline_runs_from_markdown(raw)


def _inline_visible_text(text: str) -> str:
    return "".join(run_text for run_text, _fmt in _inline_runs_from_text(text))


def _add_inline_runs(paragraph, text: str, *, force_bold: bool = False) -> None:
    for run_text, fmt in _inline_runs_from_text(_tidy(text)):
        if not run_text:
            continue
        run = paragraph.add_run(run_text)
        run.bold = bool(force_bold or fmt.get("bold"))
        run.italic = bool(fmt.get("italic"))
        run.underline = bool(fmt.get("underline"))
        _force_run_formatting(run)


def _safe_add_paragraph(doc, text: str, style: str | None = None):
    """Adaugă paragraf cu JUSTIFY + black + TNR forțate."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    text = _tidy(text)
    try:
        p = doc.add_paragraph(style=style) if style else doc.add_paragraph()
    except KeyError:
        p = doc.add_paragraph()

    p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    try:
        from docx.shared import Pt
        p.paragraph_format.space_after = Pt(BODY_SPACE_AFTER_PT)
        p.paragraph_format.space_before = Pt(0)
    except Exception:
        pass

    _add_inline_runs(p, text)

    return p


def _paragraph_lines(chunk: str) -> list[str]:
    return [l.strip() for l in chunk.splitlines() if l.strip()]


def _is_markdown_table_line(line: str) -> bool:
    stripped = str(line or "").strip()
    if not stripped:
        return False
    if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
        return True
    return bool(_MARKDOWN_TABLE_SEPARATOR_RE.fullmatch(stripped))


def _split_table_segments(lines: list[str]) -> list[tuple[str, list[str]]]:
    segments: list[tuple[str, list[str]]] = []
    current_kind: str | None = None
    current: list[str] = []

    def flush() -> None:
        nonlocal current_kind, current
        if current and current_kind:
            segments.append((current_kind, current))
        current_kind = None
        current = []

    for line in lines:
        kind = "table" if _is_markdown_table_line(line) else "text"
        if current and kind != current_kind:
            flush()
        current_kind = kind
        current.append(line)
    flush()
    return segments


def _parse_markdown_table(lines: list[str]) -> list[list[str]] | None:
    table_lines = [line.strip() for line in lines if _is_markdown_table_line(line)]
    if len(table_lines) < 2:
        return None
    rows = []

    for line in table_lines:
        cells = [html_module.unescape(cell) for cell in split_markdown_row(line)]
        if cells and all(re.fullmatch(r":?-{3,}:?", c or "") for c in cells):
            continue
        rows.append(cells)
    if len(rows) < 1:
        return None
    width = max(len(r) for r in rows)
    if width < 2:
        return None
    return [r + [""] * (width - len(r)) for r in rows]


def _span_int(value, default: int = 1) -> int:
    try:
        span = int(str(value or "").strip())
    except (TypeError, ValueError):
        return default
    return max(1, min(50, span))


def _table_cells_from_rows(
    rows: list[list[str]],
    *,
    header_rows: int = 1,
) -> list[list[DocTableCell]]:
    return [
        [
            DocTableCell(text=str(value or ""), header=r_idx < header_rows)
            for value in row
        ]
        for r_idx, row in enumerate(rows or [])
    ]


def _rows_from_table_cells(table: list[list[DocTableCell]]) -> list[list[str]]:
    return [[cell.text for cell in row] for row in table or []]


def _inline_html_start_tag(tag: str, attrs) -> str:
    tag = str(tag or "").lower()
    if tag not in {"b", "strong", "i", "em", "u", "span"}:
        return ""
    if tag == "span":
        attrs_map = {str(k).lower(): str(v or "") for k, v in (attrs or []) if k}
        style = attrs_map.get("style", "")
        if style:
            return f'<span style="{html_module.escape(style, quote=True)}">'
    return f"<{tag}>"


class _TableHTMLParser(HTMLParser):
    """Parse a single HTML table into cells, preserving row/col spans."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[DocTableCell]] = []
        self._table_depth = 0
        self._row: list[DocTableCell] | None = None
        self._cell: dict | None = None

    def _finish_cell(self) -> None:
        if self._cell is None:
            return
        if self._row is None:
            self._row = []
        text = _tidy("".join(self._cell.get("parts", [])))
        self._row.append(DocTableCell(
            text=text,
            rowspan=_span_int(self._cell.get("rowspan")),
            colspan=_span_int(self._cell.get("colspan")),
            header=bool(self._cell.get("header")),
        ))
        self._cell = None

    def _finish_row(self) -> None:
        self._finish_cell()
        if self._row:
            self.rows.append(self._row)
        self._row = None

    def _append_cell_break(self) -> None:
        if self._cell is None:
            return
        parts = self._cell.setdefault("parts", [])
        if parts and not str(parts[-1]).endswith(("\n", " ")):
            parts.append("\n")

    def handle_starttag(self, tag, attrs):
        tag = str(tag or "").lower()
        if tag == "table":
            self._table_depth += 1
            return
        if self._table_depth != 1:
            return
        if tag == "tr":
            self._finish_row()
            self._row = []
            return
        if tag in ("td", "th"):
            if self._row is None:
                self._row = []
            self._finish_cell()
            attrs_map = {str(k).lower(): v for k, v in (attrs or []) if k}
            self._cell = {
                "parts": [],
                "rowspan": attrs_map.get("rowspan"),
                "colspan": attrs_map.get("colspan"),
                "header": tag == "th",
            }
            return
        if tag == "br":
            self._append_cell_break()
            return
        if self._cell is not None and tag in {"b", "strong", "i", "em", "u", "span"}:
            preserved = _inline_html_start_tag(tag, attrs)
            if preserved:
                self._cell.setdefault("parts", []).append(preserved)

    def handle_endtag(self, tag):
        tag = str(tag or "").lower()
        if tag == "table":
            if self._table_depth == 1:
                self._finish_row()
            self._table_depth = max(0, self._table_depth - 1)
            return
        if self._table_depth != 1:
            return
        if tag in ("td", "th"):
            self._finish_cell()
        elif tag == "tr":
            self._finish_row()
        elif tag in ("p", "div", "li"):
            self._append_cell_break()
        elif self._cell is not None and tag in {"b", "strong", "i", "em", "u", "span"}:
            self._cell.setdefault("parts", []).append(f"</{tag}>")

    def handle_data(self, data):
        if self._cell is not None and data:
            self._cell.setdefault("parts", []).append(data)


def _parse_html_table(html: str) -> list[list[DocTableCell]] | None:
    parser = _TableHTMLParser()
    try:
        parser.feed(str(html or ""))
        parser.close()
    except Exception:
        return None
    rows = [row for row in parser.rows if row]
    return rows or None


def _html_fragment_to_text(fragment: str, *, preserve_inline: bool = False) -> str:
    text = str(fragment or "")
    if not _SUPPORTED_HTML_TAG_RE.search(text):
        return text
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(
        r"</(?:p|div|h[1-6]|tr|pre|ul|ol|table|caption|section|article)\s*>",
        "\n\n",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<li[^>]*>", "• ", text, flags=re.IGNORECASE)
    text = re.sub(r"</li\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<t[dh]\b[^>]*>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"</t[dh]\s*>", " ", text, flags=re.IGNORECASE)
    protected: dict[str, str] = {}
    if preserve_inline:
        def protect(match) -> str:
            key = f"@@BATCHOCR_INLINE_{len(protected)}@@"
            protected[key] = match.group(0)
            return key
        text = _INLINE_HTML_TAG_RE.sub(protect, text)
    text = _SUPPORTED_HTML_TAG_RE.sub("", text)
    for key, value in protected.items():
        text = text.replace(key, value)
    text = html_module.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _table_block_from_cells(table: list[list[DocTableCell]]) -> DocBlock:
    return DocBlock(kind="table", rows=_rows_from_table_cells(table), table=table)


def _table_block_from_rows(rows: list[list[str]]) -> DocBlock:
    return DocBlock(kind="table", rows=rows, table=_table_cells_from_rows(rows))


def _explicit_heading_style(text: str) -> tuple[str, str] | None:
    stripped = str(text or "").strip()
    if not stripped:
        return None
    m = re.match(r"^(#{1,4})\s+(.+?)\s*#*\s*$", stripped)
    if m:
        level = min(4, len(m.group(1)))
        return (m.group(2).strip(), f"Heading {level}")
    if re.match(r"^(?:Art\.?|Articolul)\s+\d+[\w.)-]*\b", stripped, flags=re.IGNORECASE):
        return (stripped, "Heading 2")
    if re.match(r"^(?:Capitolul|Secțiunea|Sectiunea|Anexa)\s+[\w\dIVXLCDM.)-]+", stripped, flags=re.IGNORECASE):
        return (stripped, "Heading 1")
    letters = [ch for ch in stripped if ch.isalpha()]
    if letters and len(stripped) <= 80:
        upper_ratio = sum(1 for ch in letters if ch.upper() == ch) / len(letters)
        if upper_ratio >= 0.75 and len(letters) >= 5:
            return (stripped, "Heading 1")
    if stripped.endswith(":") and len(stripped) <= 70 and "\n" not in stripped:
        return (stripped, "Heading 2")
    return None


def _blocks_from_lines(
    lines: list[str],
    *,
    detect_lists: bool = True,
    detect_headings: bool = False,
    heading_style: str | None = None,
) -> list[DocBlock]:
    segments = _split_table_segments(lines)
    if any(kind == "table" for kind, _ in segments) and not (
        len(segments) == 1 and segments[0][0] == "table"
    ):
        blocks: list[DocBlock] = []
        for kind, segment_lines in segments:
            if kind == "table":
                table_rows = _parse_markdown_table(segment_lines)
                if table_rows:
                    blocks.append(_table_block_from_rows(table_rows))
                else:
                    blocks.append(DocBlock(kind="paragraph", text=" ".join(segment_lines), style=heading_style))
            else:
                blocks.extend(_blocks_from_lines(
                    segment_lines,
                    detect_lists=detect_lists,
                    detect_headings=detect_headings,
                    heading_style=heading_style,
                ))
        return blocks

    table_rows = _parse_markdown_table(lines)
    if table_rows:
        return [_table_block_from_rows(table_rows)]

    full_text = " ".join(lines)

    if detect_lists:
        inline = _try_split_inline_bullets(full_text)
        if inline:
            intro, items = inline
            blocks = []
            if intro:
                blocks.append(DocBlock(kind="paragraph", text=intro, style=heading_style))
            blocks.extend(DocBlock(kind="list_item", text=item, list_kind="bullet") for item in items)
            return blocks

        if len(lines) == 1 and heading_style is None:
            stripped = lines[0].lstrip()
            marker = stripped[0] if stripped else ""
            ltype, content = _detect_list_item(lines[0])
            if ltype == "bullet" and content:
                ambiguous = marker in ("e", "E")
                if not ambiguous or content[0].isupper():
                    return [DocBlock(kind="list_item", text=content, list_kind="bullet")]

        list_items: list[tuple[str, str]] = []
        all_list = True
        for line in lines:
            ltype, content = _detect_list_item(line)
            if ltype is None:
                all_list = False
                break
            list_items.append((ltype, content))

        if all_list and len(list_items) >= 2:
            uppercase_count = sum(1 for _, c in list_items if c and c[0].isupper())
            if uppercase_count >= max(2, (len(list_items) * 3) // 4):
                blocks: list[DocBlock] = []
                for (ltype, content), line in zip(list_items, lines):
                    if ltype == "bullet":
                        blocks.append(DocBlock(kind="list_item", text=content, list_kind="bullet"))
                    else:
                        # Păstrează numerotările juridice verbatim.
                        blocks.append(DocBlock(kind="paragraph", text=line.strip()))
                return blocks

    if heading_style:
        return [DocBlock(kind="heading", text=full_text, style=heading_style)]

    if detect_headings:
        heading = _explicit_heading_style(full_text)
        if heading:
            heading_text, style = heading
            return [DocBlock(kind="heading", text=heading_text, style=style)]

    return [DocBlock(kind="paragraph", text=full_text)]


def _blocks_from_plain_text(
    text: str,
    *,
    detect_lists: bool = True,
    detect_headings: bool = False,
) -> list[DocBlock]:
    blocks: list[DocBlock] = []
    for chunk in _PARA_SEP.split(str(text or "")):
        lines = _paragraph_lines(chunk)
        if lines:
            blocks.extend(_blocks_from_lines(
                lines,
                detect_lists=detect_lists,
                detect_headings=detect_headings,
            ))
    return blocks


def blocks_from_text(
    text: str,
    *,
    detect_lists: bool = True,
    detect_headings: bool = False,
) -> list[DocBlock]:
    raw = str(text or "")
    if not _HTML_TABLE_RE.search(raw):
        return _blocks_from_plain_text(
            _html_fragment_to_text(raw, preserve_inline=True),
            detect_lists=detect_lists,
            detect_headings=detect_headings,
        )

    blocks: list[DocBlock] = []
    pos = 0
    for match in _HTML_TABLE_RE.finditer(raw):
        before = _html_fragment_to_text(raw[pos:match.start()], preserve_inline=True)
        if before.strip():
            blocks.extend(_blocks_from_plain_text(
                before,
                detect_lists=detect_lists,
                detect_headings=detect_headings,
            ))

        table = _parse_html_table(match.group(0))
        if table:
            blocks.append(_table_block_from_cells(table))
        else:
            fallback = _html_fragment_to_text(match.group(0), preserve_inline=True)
            if fallback.strip():
                blocks.extend(_blocks_from_plain_text(
                    fallback,
                    detect_lists=detect_lists,
                    detect_headings=detect_headings,
                ))
        pos = match.end()

    after = _html_fragment_to_text(raw[pos:], preserve_inline=True)
    if after.strip():
        blocks.extend(_blocks_from_plain_text(
            after,
            detect_lists=detect_lists,
            detect_headings=detect_headings,
        ))
    return blocks


def _table_geometry(table_rows: list[list[DocTableCell]]):
    occupied: set[tuple[int, int]] = set()
    anchors: list[tuple[int, int, DocTableCell]] = []
    total_rows = len(table_rows or [])
    total_cols = 0

    for r_idx, row in enumerate(table_rows or []):
        c_idx = 0
        for raw_cell in row:
            while (r_idx, c_idx) in occupied:
                c_idx += 1
            cell = DocTableCell(
                text=raw_cell.text,
                rowspan=_span_int(raw_cell.rowspan),
                colspan=_span_int(raw_cell.colspan),
                header=bool(raw_cell.header),
            )
            anchors.append((r_idx, c_idx, cell))
            for rr in range(r_idx, r_idx + cell.rowspan):
                for cc in range(c_idx, c_idx + cell.colspan):
                    occupied.add((rr, cc))
            total_rows = max(total_rows, r_idx + cell.rowspan)
            total_cols = max(total_cols, c_idx + cell.colspan)
            c_idx += cell.colspan
        total_cols = max(total_cols, c_idx)

    return total_rows, total_cols, anchors


def _configure_table_width(table) -> None:
    try:
        table.autofit = True
    except Exception:
        pass

    try:
        from docx.oxml.ns import qn
        from lxml.etree import SubElement

        tbl = table._tbl
        tblPr = tbl.find(qn("w:tblPr"))
        if tblPr is None:
            tblPr = SubElement(tbl, qn("w:tblPr"))
        for existing in tblPr.findall(qn("w:tblW")):
            tblPr.remove(existing)
        tblW = SubElement(tblPr, qn("w:tblW"))
        tblW.set(qn("w:type"), "auto")
        tblW.set(qn("w:w"), "0")
    except Exception:
        pass


def _format_table_cell(cell, *, header: bool = False) -> None:
    try:
        from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT
        cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER
    except Exception:
        pass

    for p in cell.paragraphs:
        try:
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            from docx.shared import Pt

            p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.space_before = Pt(0)
        except Exception:
            pass
        for run in p.runs:
            if header:
                run.bold = True
            _force_run_formatting(run)


def _set_table_cell_text(cell, text: str, *, header: bool = False) -> None:
    cell.text = ""
    if cell.paragraphs:
        p = cell.paragraphs[0]
    else:
        p = cell.add_paragraph()
    _add_inline_runs(p, text, force_bold=header)
    _format_table_cell(cell, header=header)


def _emit_table_cells(
    doc,
    table_rows: list[list[DocTableCell]],
    *,
    header_rows: int = 1,
) -> None:
    total_rows, total_cols, anchors = _table_geometry(table_rows)
    if total_rows <= 0 or total_cols <= 0:
        return

    table = doc.add_table(rows=total_rows, cols=total_cols)
    try:
        table.style = "Table Grid"
    except KeyError:
        pass

    _configure_table_width(table)

    header_row_indices = set(range(min(header_rows, total_rows)))
    for r_idx, _c_idx, cell in anchors:
        if cell.header:
            header_row_indices.add(r_idx)

    for r_idx, c_idx, cell in anchors:
        docx_cell = table.cell(r_idx, c_idx)
        if cell.rowspan > 1 or cell.colspan > 1:
            try:
                docx_cell = docx_cell.merge(
                    table.cell(r_idx + cell.rowspan - 1, c_idx + cell.colspan - 1)
                )
            except Exception:
                docx_cell = table.cell(r_idx, c_idx)
        _set_table_cell_text(
            docx_cell,
            cell.text,
            header=cell.header or r_idx in header_row_indices,
        )

    for row in table.rows:
        _mark_row_no_split(row)

    # Marchează rândurile header ca header (Word repetă la page break)
    for r_idx in sorted(header_row_indices):
        if 0 <= r_idx < len(table.rows):
            _mark_row_as_header(table.rows[r_idx])


def _emit_table(doc, rows: list[list[str]], *, header_rows: int = 1) -> None:
    if not rows:
        return
    _emit_table_cells(
        doc,
        _table_cells_from_rows(rows, header_rows=header_rows),
        header_rows=header_rows,
    )


def _mark_row_no_split(row) -> None:
    """Cere Word să nu rupă rândul de tabel între pagini."""
    try:
        from docx.oxml.ns import qn
        from lxml.etree import SubElement
        tr = row._tr
        trPr = tr.find(qn("w:trPr"))
        if trPr is None:
            trPr = SubElement(tr, qn("w:trPr"))
        for existing in trPr.findall(qn("w:cantSplit")):
            trPr.remove(existing)
        SubElement(trPr, qn("w:cantSplit"))
    except Exception:
        pass


def _mark_row_as_header(row) -> None:
    """Adaugă w:tblHeader la rândul de tabel pentru repetare la page break."""
    try:
        from docx.oxml.ns import qn
        from lxml.etree import SubElement
        tr = row._tr
        trPr = tr.find(qn("w:trPr"))
        if trPr is None:
            trPr = SubElement(tr, qn("w:trPr"))
        # Elimină tblHeader existent
        for existing in trPr.findall(qn("w:tblHeader")):
            trPr.remove(existing)
        SubElement(trPr, qn("w:tblHeader"))
    except Exception:
        pass


def _emit_paragraph(doc, lines: list[str], heading_style: str | None = None) -> None:
    """Backward-compatible wrapper around the DOCX IR parser."""
    for block in _blocks_from_lines(lines, heading_style=heading_style):
        _emit_block(doc, block)


def _emit_block(doc, block: DocBlock) -> None:
    if block.kind == "blank":
        doc.add_paragraph("")
    elif block.kind == "page_break":
        from docx.enum.text import WD_BREAK
        p = doc.add_paragraph()
        p.add_run().add_break(WD_BREAK.PAGE)
    elif block.kind == "table":
        if block.table:
            _emit_table_cells(doc, block.table)
        else:
            _emit_table(doc, block.rows or [])
    elif block.kind == "list_item":
        if block.list_kind == "bullet":
            _safe_add_paragraph(doc, block.text, style="List Bullet")
        else:
            _safe_add_paragraph(doc, block.text)
    elif block.kind == "heading":
        _safe_add_paragraph(doc, block.text, style=block.style or "Heading 2")
    else:
        _safe_add_paragraph(doc, block.text, style=block.style)


def _write_blocks(blocks: list[DocBlock], dest: Path) -> None:
    from docx import Document
    doc = Document()
    _configure_document(doc)
    for block in blocks:
        _emit_block(doc, block)
    _finalize_document_formatting(doc)
    doc.save(str(dest))
    _nuclear_xml_fix(dest)


def blocks_from_structured_paragraphs(paragraphs: list[tuple[str, float]]) -> list[DocBlock]:
    real_heights = [h for _, h in paragraphs if h > 0]
    if not real_heights:
        full_text = "\n\n".join(t for t, _ in paragraphs)
        return blocks_from_text(full_text, detect_lists=True, detect_headings=False)

    real_heights.sort()
    # With one title and one body paragraph, the upper median is the title
    # itself and no heading can ever be detected. Prefer the lower body size.
    median = real_heights[(len(real_heights) - 1) // 2]
    heading_threshold = median * 1.40
    sub_threshold = median * 1.15

    blocks: list[DocBlock] = []
    for text, h in paragraphs:
        if not str(text or "").strip() and h == 0:
            blocks.append(DocBlock(kind="blank"))
            continue
        if not str(text or "").strip() and h == PAGE_BREAK_HEIGHT:
            blocks.append(DocBlock(kind="page_break"))
            continue
        if h == -1.0:
            stripped = str(text or "").lstrip()
            if _NUMBER_RE.match(stripped):
                blocks.append(DocBlock(kind="paragraph", text=stripped))
                continue
            content = _strip_bullet_artifact(str(text or ""))
            if content:
                blocks.append(DocBlock(kind="list_item", text=content, list_kind="bullet"))
            continue

        raw_text = str(text or "")
        if _HTML_TABLE_RE.search(raw_text):
            blocks.extend(blocks_from_text(raw_text, detect_lists=True, detect_headings=False))
            continue

        lines = _paragraph_lines(raw_text)
        if not lines:
            continue
        if h >= heading_threshold:
            style = "Heading 1"
        elif h >= sub_threshold:
            style = "Heading 2"
        else:
            style = None
        blocks.extend(_blocks_from_lines(lines, heading_style=style))
    return blocks


def _finalize_document_formatting(doc) -> None:
    """Plasă de siguranță: iterează TOATE paragrafele/runs-urile și forțează formatul."""
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    for p in doc.paragraphs:
        p.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
        try:
            from docx.shared import Pt
            p.paragraph_format.space_after = Pt(BODY_SPACE_AFTER_PT)
            p.paragraph_format.space_before = Pt(0)
        except Exception:
            pass
        for run in p.runs:
            _force_run_formatting(run)


def _nuclear_xml_fix(dest: Path) -> None:
    """OPȚIUNEA NUCLEARĂ — ultimul recurs, aplicată după `doc.save()`.
    Deschide DOCX-ul ca ZIP, în document.xml/styles.xml/numbering.xml:
      • orice <w:rFonts .../> → <w:rFonts w:ascii="TNR" w:hAnsi="TNR" w:cs="TNR" w:eastAsia="TNR"/>
      • orice <w:color .../>  → <w:color w:val="000000"/>
      • numbering.xml: caractere bullet din private-use-area (Symbol font)
        sunt înlocuite cu echivalente Unicode standard disponibile în TNR:
          U+F0B7 (Symbol bullet) → U+2022 (•)
          U+F0A7 (Symbol section) → U+25AA (▪)
          U+F076 (Symbol filled square) → U+25CF (●)
        Altfel Word afișează □ (glyph missing) pentru bullets.
    Nu atinge theme1.xml. Garantează TNR + negru + bullets vizibile."""
    import zipfile

    TARGET_XMLS = ("word/document.xml", "word/styles.xml",
                   "word/numbering.xml", "word/stylesWithEffects.xml")
    RFONTS_CLEAN = (
        f'<w:rFonts w:ascii="{FONT}" w:hAnsi="{FONT}" '
        f'w:cs="{FONT}" w:eastAsia="{FONT}"/>'
    )
    COLOR_CLEAN = '<w:color w:val="000000"/>'

    _rfonts_re = re.compile(r"<w:rFonts\b[^>]*/>")
    _color_re = re.compile(r"<w:color\b[^>]*/>")

    # Mapă bullet chars din Symbol-font private-use-area → Unicode standard
    # care există în Times New Roman. Aplicat DOAR în numbering.xml.
    _BULLET_CHAR_MAP = {
        "\uF0B7": "\u2022",  # Symbol bullet → BULLET (•)
        "\uF0A7": "\u25AA",  # Symbol section → BLACK SMALL SQUARE (▪)
        "\uF076": "\u25CF",  # Symbol filled square → BLACK CIRCLE (●)
        "\uF0A8": "\u25E6",  # Symbol white bullet → WHITE BULLET (◦)
        "\uF0D8": "\u25B8",  # Symbol triangle → BLACK SMALL TRIANGLE (▸)
    }

    def _replace_bullet_chars(xml_text: str) -> str:
        # Înlocuiește în val="..." din <w:lvlText> dar și oriunde apar
        # (simplu și sigur — caracterele astea nu apar în text normal).
        for src, dst in _BULLET_CHAR_MAP.items():
            if src in xml_text:
                xml_text = xml_text.replace(src, dst)
        return xml_text

    tmp = dest.with_suffix(dest.suffix + ".tmp")
    try:
        with zipfile.ZipFile(dest, "r") as zin:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
                for item in zin.infolist():
                    data = zin.read(item.filename)
                    if item.filename in TARGET_XMLS:
                        text = data.decode("utf-8", errors="replace")
                        text = _rfonts_re.sub(RFONTS_CLEAN, text)
                        text = _color_re.sub(COLOR_CLEAN, text)
                        if item.filename == "word/numbering.xml":
                            text = _replace_bullet_chars(text)
                        data = text.encode("utf-8")
                    zout.writestr(item, data)
        try:
            tmp.replace(dest)
        except PermissionError as replace_error:
            # Some SMB/network shares allow writing the file but deny the
            # delete/rename permission required by os.replace. Fall back to a
            # plain overwrite; if the target is locked by Word, keep the
            # already-saved DOCX instead of failing the whole OCR job.
            try:
                fixed_bytes = tmp.read_bytes()
                with dest.open("wb") as fh:
                    fh.write(fixed_bytes)
            except PermissionError:
                print(f"[docx] XML post-process skipped; cannot replace locked file {dest}: {replace_error}")
                return
    except Exception:
        if tmp.exists():
            tmp.unlink()
        raise
    finally:
        if tmp.exists():
            tmp.unlink()


def extract_docx_text(dest: Path) -> str:
    """Extract visible text from a generated DOCX for regression checks."""
    import xml.etree.ElementTree as ET
    import zipfile

    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    try:
        with zipfile.ZipFile(dest) as zf:
            xml = zf.read("word/document.xml")
    except Exception:
        return ""
    try:
        root = ET.fromstring(xml)
    except Exception:
        return ""

    chunks: list[str] = []
    for p in root.findall(".//w:p", ns):
        parts: list[str] = []
        for node in p.iter():
            tag = str(node.tag).split("}")[-1]
            if tag == "t" and node.text:
                parts.append(node.text)
            elif tag == "tab":
                parts.append("\t")
            elif tag == "br":
                parts.append("\n")
        text = "".join(parts).strip()
        if text:
            chunks.append(text)
    return "\n\n".join(chunks)


_DOCX_COMPARE_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def _visible_text_for_compare(text: str) -> str:
    raw = str(text or "")
    if _SUPPORTED_HTML_TAG_RE.search(raw):
        raw = _html_fragment_to_text(raw)
    return _inline_visible_text(raw)


def _compare_tokens(text: str) -> list[str]:
    lines: list[str] = []
    for line in _visible_text_for_compare(text).splitlines():
        if _MARKDOWN_TABLE_SEPARATOR_RE.fullmatch(line.strip()):
            continue
        if _is_markdown_table_line(line):
            line = " ".join(split_markdown_row(line))
        else:
            line = re.sub(r"^\s*#{1,6}\s+", "", line)
            marker = _BULLET_RE.match(line)
            if marker:
                line = marker.group(2)
        lines.append(line)
    return re.findall(r"\w+|[^\w\s]", "\n".join(lines), re.UNICODE)


def _compare_blocks(text: str) -> list[str]:
    return [
        _tidy(block)
        for block in _PARA_SEP.split(_visible_text_for_compare(text))
        if _tidy(block)
    ]


def _ordered_token_hit_ratio(expected: list[str], actual: list[str]) -> float:
    if not expected:
        return 1.0
    pos = 0
    hits = 0
    for token in actual:
        if pos >= len(expected):
            break
        if token == expected[pos]:
            hits += 1
            pos += 1
    return hits / max(1, len(expected))


def _sequence_token_hit_ratio(expected: list[str], actual: list[str]) -> float:
    if not expected:
        return 1.0
    if not actual:
        return 0.0
    matcher = SequenceMatcher(None, expected, actual, autojunk=False)
    hits = sum(block.size for block in matcher.get_matching_blocks())
    return hits / max(1, len(expected))


def text_matches_expected(actual_text: str, expected_text: str) -> bool:
    # Formatting may remove Markdown markers, but never words, repetitions,
    # numbers or their order. Similarity thresholds concealed lost OCR content.
    return _compare_tokens(actual_text) == _compare_tokens(expected_text)


def docx_matches_text(dest: Path, expected_text: str) -> bool:
    """Return False when generated DOCX lost, reordered, or collapsed OCR text.

    DOCX formatting can be lossy when a structured OCR path reorders or drops
    blocks. TXT is the source of truth, so a formatted DOCX that fails this
    check is rewritten in a simpler mode by BatchProcessor.
    """
    return text_matches_expected(extract_docx_text(dest), expected_text)


def structured_paragraphs_match_text(
    paragraphs: list[tuple[str, float]] | None,
    expected_text: str,
) -> bool:
    if not paragraphs:
        return False
    structured_text = "\n\n".join(
        str(text or "").strip()
        for text, _height in paragraphs
        if str(text or "").strip()
    )
    return text_matches_expected(structured_text, expected_text)


# ---------------------------------------------------------------------------
# Nivel 0 – plain
# ---------------------------------------------------------------------------

def write_plain(text: str, dest: Path) -> None:
    """Keep literal OCR text, including table/Markdown notation and line breaks."""
    from docx import Document
    doc = Document()
    _configure_document(doc)
    for chunk in _PARA_SEP.split(str(text or "")):
        if chunk.strip():
            paragraph = doc.add_paragraph()
            _force_run_formatting(paragraph.add_run(chunk))
    _finalize_document_formatting(doc)
    doc.save(str(dest))
    _nuclear_xml_fix(dest)


# ---------------------------------------------------------------------------
# Nivel 1 – liste + paragrafare
# ---------------------------------------------------------------------------

def write_with_lists(text: str, dest: Path) -> None:
    _write_blocks(blocks_from_text(text, detect_lists=True, detect_headings=False), dest)


def write_with_headings(text: str, dest: Path) -> None:
    _write_blocks(blocks_from_text(text, detect_lists=True, detect_headings=True), dest)


class _RichInlineParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = [{"bold": False, "italic": False, "underline": False}]
        self.runs: list[tuple[str, dict]] = []

    def handle_starttag(self, tag, attrs):
        cur = dict(self.stack[-1])
        tag = tag.lower()
        attrs = dict(attrs or [])
        style = attrs.get("style", "").lower()
        if tag in ("b", "strong") or "font-weight: bold" in style or "font-weight:bold" in style:
            cur["bold"] = True
        if tag in ("i", "em") or "font-style: italic" in style or "font-style:italic" in style:
            cur["italic"] = True
        if tag == "u" or "text-decoration: underline" in style or "text-decoration:underline" in style:
            cur["underline"] = True
        if tag == "br":
            self.runs.append(("\n", dict(cur)))
            return
        self.stack.append(cur)

    def handle_endtag(self, tag):
        if tag.lower() != "br" and len(self.stack) > 1:
            self.stack.pop()

    def handle_data(self, data):
        if data:
            self.runs.append((data, dict(self.stack[-1])))


def _alignment_from_rich(value: str):
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    return {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
        "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
    }.get(value or "", WD_ALIGN_PARAGRAPH.JUSTIFY)


def _pt_from_rich(value: str):
    from docx.shared import Pt
    m = re.fullmatch(r"(10|11|12|14|16|18)pt", str(value or ""))
    return Pt(int(m.group(1))) if m else None


def _add_rich_paragraph(doc, item: dict) -> None:
    from docx.shared import Pt

    fmt = item.get("format") if isinstance(item.get("format"), dict) else {}
    block_style = fmt.get("style") or "body"
    if block_style == "heading1":
        style = "Heading 1"
    elif block_style == "heading2":
        style = "Heading 2"
    else:
        style = None

    text = _tidy(str(item.get("text", "")))
    html = str(item.get("html", "") or "")
    try:
        p = doc.add_paragraph(style=style) if style else doc.add_paragraph()
    except KeyError:
        p = doc.add_paragraph()
    p.paragraph_format.alignment = _alignment_from_rich(fmt.get("align", ""))
    p.paragraph_format.space_after = Pt(BODY_SPACE_AFTER_PT)
    p.paragraph_format.space_before = Pt(0)
    if block_style == "quote":
        p.paragraph_format.left_indent = Pt(18)

    size = _pt_from_rich(fmt.get("fontSize", ""))
    parser = _RichInlineParser()
    if html:
        parser.feed(html)
    parsed_text = "".join(value for value, _format in parser.runs)
    runs = parser.runs if parser.runs and text_matches_expected(parsed_text, text) else [(text, {})]
    for run_text, run_fmt in runs:
        if not run_text:
            continue
        run = p.add_run(run_text)
        run.bold = bool(run_fmt.get("bold"))
        run.italic = bool(run_fmt.get("italic"))
        run.underline = bool(run_fmt.get("underline"))
        if size is not None:
            run.font.size = size
        _force_run_formatting(run)


def write_rich_paragraphs(paragraphs: list[dict], dest: Path) -> None:
    """Write edited preview paragraphs with minimal rich formatting."""
    from docx import Document
    doc = Document()
    _configure_document(doc)
    for item in paragraphs:
        text = str(item.get("text", "")).strip()
        html = str(item.get("html", "") or "")
        if text or html:
            lines = _paragraph_lines(text)
            has_table = any(_is_markdown_table_line(line) for line in lines)
            has_html_table = bool(_HTML_TABLE_RE.search(html) or _HTML_TABLE_RE.search(text))
            fmt = item.get("format") if isinstance(item.get("format"), dict) else {}
            has_rich = bool(
                html
                or fmt.get("style") not in (None, "", "body")
                or fmt.get("align")
                or fmt.get("fontSize")
            )
            if has_html_table:
                for block in blocks_from_text(html if _HTML_TABLE_RE.search(html) else text):
                    _emit_block(doc, block)
                continue
            if has_table or not has_rich:
                for block in blocks_from_text(text):
                    _emit_block(doc, block)
                continue
            _add_rich_paragraph(doc, item)
    _finalize_document_formatting(doc)
    doc.save(str(dest))
    _nuclear_xml_fix(dest)


# ---------------------------------------------------------------------------
# Nivel 2 – nivel 1 + mărimi (titluri / subtitluri din bbox heights)
# ---------------------------------------------------------------------------

def write_with_sizes(
    paragraphs: list[tuple[str, float]],
    dest: Path,
) -> None:
    """`paragraphs` = listă de (text_paragraf, înălțime_medie_bbox_în_pixeli).
    h == -1.0 → sentinel list item (Docling). h > 0 → heading detection pe mărime."""
    _write_blocks(blocks_from_structured_paragraphs(paragraphs), dest)


# ---------------------------------------------------------------------------
# Nivel 3 – pdf2docx (PDF-uri cu layer text)
# ---------------------------------------------------------------------------

def has_text_layer(pdf_path: str, min_total_chars: int = 1) -> bool:
    """True doar dacă fișierul e un PDF clar nativ digital.
    Imaginile (jpg/png/tiff/etc.) returnează False — nu au text layer."""
    if Path(pdf_path).suffix.lower() != ".pdf":
        return False
    import fitz
    doc = fitz.open(pdf_path)
    try:
        total_chars = 0
        for page in doc:
            total_chars += len(page.get_text().strip())

            page_area = page.rect.width * page.rect.height
            if page_area <= 0:
                continue
            for img in page.get_images(full=True):
                xref = img[0]
                try:
                    rects = page.get_image_rects(xref)
                except Exception:
                    rects = []
                for r in rects:
                    if r.width * r.height > page_area * 0.5:
                        return False

        return total_chars >= min_total_chars
    finally:
        doc.close()


def write_high_fidelity(pdf_path: str, dest: Path, *, expected_text: str | None = None) -> bool:
    """Convert native PDF layout only when it preserves the processed text."""
    import tempfile
    dest = Path(dest)
    try:
        from pdf2docx import Converter
    except ImportError:
        return False
    cv = None
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".batchocr-docx-", dir=dest.parent) as work:
            candidate = Path(work) / "candidate.docx"
            cv = Converter(pdf_path)
            cv.convert(str(candidate))
            if not candidate.is_file() or not candidate.stat().st_size:
                return False
            if expected_text is not None:
                if not text_matches_expected(extract_docx_text(candidate), expected_text):
                    return False
            _nuclear_xml_fix(candidate)
            candidate.replace(dest)
            return True
    except Exception as e:
        print(f"[docx_writer] pdf2docx failed on {pdf_path}: {e}")
        return False
    finally:
        if cv is not None:
            try:
                cv.close()
            except Exception as error:
                print(f"[docx_writer] cannot close PDF converter: {error}")
