"""HTML writer for OCR text output.

The writer is intentionally conservative: it preserves OCR text order, escapes
all user text, renders markdown tables as real HTML tables, and avoids
typographic dash glyphs in generated Monitorul Oficial HTML output.
"""

from __future__ import annotations

import html
import re
from pathlib import Path
from .markdown_tables import split_markdown_row


_PARA_SEP = re.compile(r"\n\s*\n")
_DASH_TRANSLATION = str.maketrans({
    "\u2014": "-",
    "\u2013": "-",
})
_TABLE_SEPARATOR_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$")


def _normalize_for_html(text: str) -> str:
    return html.unescape(str(text or "")).translate(_DASH_TRANSLATION)


def _split_markdown_row(line: str) -> list[str]:
    return split_markdown_row(line)


def _markdown_table_to_html(block: str) -> str | None:
    lines = [ln.strip() for ln in str(block or "").splitlines() if ln.strip()]
    if len(lines) < 2 or not _TABLE_SEPARATOR_RE.match(lines[1]):
        return None
    rows = [_split_markdown_row(lines[0])]
    rows.extend(_split_markdown_row(ln) for ln in lines[2:])
    if not rows or not rows[0]:
        return None
    width = max(len(row) for row in rows)
    rows = [row + [""] * (width - len(row)) for row in rows]
    out = ["<table>", "<thead><tr>"]
    for cell in rows[0]:
        out.append(f"<th>{html.escape(_normalize_for_html(cell))}</th>")
    out.append("</tr></thead>")
    if len(rows) > 1:
        out.append("<tbody>")
        for row in rows[1:]:
            out.append("<tr>")
            for cell in row:
                out.append(f"<td>{html.escape(_normalize_for_html(cell))}</td>")
            out.append("</tr>")
        out.append("</tbody>")
    out.append("</table>")
    return "".join(out)


def _paragraph_to_html(block: str) -> str:
    escaped = html.escape(_normalize_for_html(block).strip())
    escaped = escaped.replace("\n", "<br>")
    return f"<p>{escaped}</p>"


def _render_text_blocks(text: str) -> list[str]:
    body: list[str] = []
    for block in _PARA_SEP.split(str(text or "").strip()):
        block = block.strip()
        if not block:
            continue
        lines = block.splitlines()
        cursor = 0
        paragraph: list[str] = []
        while cursor < len(lines):
            if cursor + 1 < len(lines) and _TABLE_SEPARATOR_RE.fullmatch(lines[cursor + 1]):
                if paragraph:
                    body.append(_paragraph_to_html("\n".join(paragraph)))
                    paragraph = []
                end = cursor + 2
                while end < len(lines) and len(split_markdown_row(lines[end])) >= 2:
                    end += 1
                table_text = "\n".join(lines[cursor:end])
                body.append(_markdown_table_to_html(table_text) or _paragraph_to_html(table_text))
                cursor = end
            else:
                paragraph.append(lines[cursor])
                cursor += 1
        if paragraph:
            body.append(_paragraph_to_html("\n".join(paragraph)))
    return body


def _render_rich_paragraph(item: dict) -> list[str]:
    from .docx_writer import _RichInlineParser, text_matches_expected

    text = str(item.get("text") or "")
    if any(_TABLE_SEPARATOR_RE.fullmatch(line) for line in text.splitlines()):
        return _render_text_blocks(text)
    parser = _RichInlineParser()
    parser.feed(str(item.get("html") or ""))
    parser.close()
    parsed_text = "".join(value for value, _format in parser.runs)
    runs = parser.runs if parser.runs and text_matches_expected(parsed_text, text) else [(text, {})]
    fragments: list[str] = []
    for value, formatting in runs:
        fragment = html.escape(_normalize_for_html(value)).replace("\n", "<br>")
        for option, tag in (("bold", "strong"), ("italic", "em"), ("underline", "u")):
            if formatting.get(option):
                fragment = f"<{tag}>{fragment}</{tag}>"
        fragments.append(fragment)
    formatting = item.get("format") if isinstance(item.get("format"), dict) else {}
    tag = {"heading1": "h1", "heading2": "h2", "quote": "blockquote"}.get(formatting.get("style"), "p")
    styles: list[str] = []
    align = formatting.get("align")
    if align in {"left", "center", "right", "justify"}:
        styles.append(f"text-align:{align}")
        styles.append(f"text-align-last:{align}")
    size = str(formatting.get("fontSize") or "")
    if re.fullmatch(r"(?:10|11|12|14|16|18)pt", size):
        styles.append(f"font-size:{size}")
    attributes = f' style="{";".join(styles)}"' if styles else ""
    return [f"<{tag}{attributes}>{''.join(fragments)}</{tag}>"]


def text_to_html(text: str, *, title: str = "OCR output", paragraphs: list[dict] | None = None) -> str:
    clean_title = _normalize_for_html(title or "OCR output").strip() or "OCR output"
    body: list[str] = [f"<h1>{html.escape(clean_title)}</h1>"]
    rich_matches = False
    if paragraphs:
        from .docx_writer import text_matches_expected
        rich_matches = text_matches_expected("\n\n".join(str(item.get("text") or "") for item in paragraphs), text)
    if rich_matches:
        for item in paragraphs:
            body.extend(_render_rich_paragraph(item))
    else:
        body.extend(_render_text_blocks(text))
    return "\n".join([
        "<!doctype html>",
        '<html lang="ro">',
        "<head>",
        '<meta charset="utf-8">',
        f"<title>{html.escape(clean_title)}</title>",
        "<style>",
        "body{font-family:'Times New Roman',serif;line-height:1.45;margin:2rem auto;max-width:980px;color:#111}",
        "h1{font-size:1.35rem;text-align:left;margin:0 0 1.25rem}",
        "p{text-align:justify;text-align-last:left;margin:0 0 .75rem}",
        "table{border-collapse:collapse;width:100%;margin:1rem 0;font-size:.95rem}",
        "th,td{border:1px solid #777;padding:.25rem .4rem;vertical-align:top}",
        "th{font-weight:700;background:#f2f2f2}",
        "</style>",
        "</head>",
        "<body>",
        *body,
        "</body>",
        "</html>",
    ])


def write_html(text: str, dest: str | Path, *, title: str = "OCR output", paragraphs: list[dict] | None = None) -> None:
    path = Path(dest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text_to_html(text, title=title, paragraphs=paragraphs), encoding="utf-8")
