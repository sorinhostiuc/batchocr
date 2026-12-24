"""Parse Markdown table cells without splitting escaped pipes or losing paths."""
from __future__ import annotations


def split_markdown_row(line: str) -> list[str]:
    body = str(line or "").strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        backslashes = len(body[:-1]) - len(body[:-1].rstrip("\\"))
        if backslashes % 2 == 0:
            body = body[:-1]
    cells: list[str] = []
    current: list[str] = []
    index = 0
    while index < len(body):
        char = body[index]
        if char == "\\" and index + 1 < len(body) and body[index + 1] in {"\\", "|"}:
            current.append(body[index + 1])
            index += 2
            continue
        if char == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
        index += 1
    cells.append("".join(current).strip())
    return cells
