"""Render the proposed patch from tool events without reading workspace files."""

from collections.abc import Iterator
from dataclasses import dataclass

from rich.text import Text

from code_agent.core.tools.patch import AddFile, DeleteFile, PatchError, PatchParser, UpdateFile

PREVIEW_LINES = 12
PREVIEW_FILES = 4

_STYLES = {
    "+": "#7ee787 on #12301f",
    "-": "#ff7b72 on #361b20",
    " ": "dim",
    "@": "cyan",
    "*": "italic cyan",
}


def literal(value: str) -> str:
    """Keep source text literal, including markup, and expose terminal control characters."""
    return "".join(c if c.isprintable() or c in "\t\n" else ascii(c)[1:-1] for c in value)


@dataclass(frozen=True)
class FileView:
    kind: str
    path: str
    rows: tuple[str, ...]
    added: int
    removed: int | None

    def header(self) -> Text:
        style = {"A": "green", "M": "cyan", "D": "red", "R": "yellow"}[self.kind]
        text = Text(self.kind + "  ", style="bold " + style)
        text.append(self.path, style="cyan")
        text.append(stats(self.added, self.removed))
        return text


def stats(added: int, removed: int | None) -> Text:
    text = Text()
    if added:
        text.append(f"  +{added}", style="green")
    if removed:
        text.append(f"  -{removed}", style="red")
    return text


def _files(raw: str) -> Iterator[FileView]:
    for op in PatchParser(raw).parse().operations:
        path = literal(op.path)
        if isinstance(op, AddFile):
            rows = tuple("+" + line for line in op.content.split("\n")[:-1])
            yield FileView("A", path, rows, len(rows), 0)
        elif isinstance(op, DeleteFile):
            yield FileView("D", path, (), 0, None)
        elif isinstance(op, UpdateFile):
            body: list[str] = []
            for index, hunk in enumerate(op.hunks):
                if index:
                    body.append("@@")
                body.extend(hunk.lines)
                if hunk.end_of_file:
                    body.append("*** End of File")
            if op.move_to:
                path += " → " + literal(op.move_to)
            yield FileView(
                "R" if op.move_to else "M",
                path,
                tuple(body),
                sum(h.additions for h in op.hunks),
                sum(h.deletions for h in op.hunks),
            )


class PatchRenderer:
    def __init__(self, raw: object) -> None:
        self.problem = ""
        self.files: tuple[FileView, ...] = ()
        try:
            self.files = tuple(_files(raw if isinstance(raw, str) else ""))
        except (PatchError, UnicodeError) as exc:
            self.problem = literal(f"Preview unavailable · {exc}")[:240]
        self.lines = sum(len(file.rows) for file in self.files)
        self.added = sum(file.added for file in self.files)
        self.removed = (
            None
            if any(file.removed is None for file in self.files)
            else sum(file.removed or 0 for file in self.files)
        )

    def summary(self, applied: bool = False) -> Text:
        if len(self.files) == 1:
            file = self.files[0]
            if not applied:
                return file.header()
            label = {"A": "Created", "M": "Edited", "D": "Deleted", "R": "Renamed"}[file.kind]
            text = Text(label + "  ", style="bold")
            text.append(file.path, style="cyan")
            text.append(stats(file.added, file.removed))
            return text
        if not self.files:
            return Text("apply_patch")
        text = Text(f"{len(self.files)} files", style="bold")
        text.append(stats(self.added, self.removed))
        if self.removed is None:
            text.append("  · deletion total unavailable", style="dim")
        return text

    def render(self, limit: int = PREVIEW_LINES) -> tuple[Text, str]:
        if self.problem:
            return Text(self.problem, style="yellow"), ""
        body = Text()
        files = self.files[:PREVIEW_FILES] if limit == PREVIEW_LINES else self.files
        shown = 0
        for file in files:
            if len(self.files) > 1:
                body.append(file.header())
                body.append("\n")
            count = min(limit - shown, len(file.rows))
            for row in file.rows[:count]:
                body.append("│ ", style="dim")
                body.append(literal(row), style=_STYLES[row[0]])
                body.append("\n")
            shown += count
            if count < len(file.rows):
                body.append("│ …\n", style="dim")
        body.remove_suffix("\n")
        hidden = []
        if self.lines > shown:
            hidden.append(f"{self.lines - shown} more lines")
        if len(files) < len(self.files):
            hidden.append(f"{len(self.files) - len(files)} more files")
        return body, " · ".join(hidden)
