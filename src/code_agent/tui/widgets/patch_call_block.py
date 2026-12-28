from typing import Any

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets import Static

from .patch_renderer import PREVIEW_LINES, PatchRenderer, literal


class PatchCallBlock(Widget):
    """Inline patch preview. Expanding the block never approves a tool call."""

    DEFAULT_CSS = """
    PatchCallBlock { height: auto; padding: 0 2; }
    PatchCallBlock > Static { height: auto; }
    PatchCallBlock > .diff, PatchCallBlock > .error { padding-left: 2; }
    PatchCallBlock > .more { padding-left: 2; color: $text-muted; }
    PatchCallBlock > .title:hover, PatchCallBlock > .more:hover { background: $boost; }
    """

    def __init__(self, params: dict[str, Any]) -> None:
        super().__init__()
        self.preview = PatchRenderer(params.get("patch"))
        self._status = Text("◌ Proposed  ", style="bold yellow")
        self._applied = False
        self._elapsed: int | None = None
        self._error = ""
        self._collapsed = False
        self._limit = PREVIEW_LINES

    def compose(self) -> ComposeResult:
        for name in ("title", "diff", "more", "error"):
            yield Static("", classes=name, markup=False)

    def on_mount(self) -> None:
        self._draw()

    def set_result(
        self, output: str, elapsed_ms: int, *, is_error: bool = False, error_type: str = ""
    ) -> None:
        self._elapsed = elapsed_ms
        if not is_error:
            self._applied = True
            self._status = Text(
                "✓ " if len(self.preview.files) == 1 else "✓ Applied  ", style="bold green"
            )
        elif error_type == "permission_denied":
            self._status = Text("⊘ Patch denied  ", style="bold yellow")
        else:
            label = (
                "Rollback incomplete" if error_type == "patch_rollback_error" else "Patch failed"
            )
            self._status = Text(f"✗ {label}  ", style="bold red")
            self._error = literal(output)
        if self.is_mounted:
            self._draw()

    def _draw(self) -> None:
        body, remaining = self.preview.render(self._limit)
        can_fold = bool(body or remaining)
        title = Text(("▸ " if self._collapsed else "▾ ") if can_fold else "  ")
        title.append(self._status)
        title.append(self.preview.summary(self._applied))
        if self._elapsed is not None:
            title.append(f"  {self._elapsed}ms", style="dim")
        self.query_one(".title", Static).update(title)
        detail = self.query_one(".diff", Static)
        detail.display = bool(body) and not self._collapsed
        detail.update(body)
        more = self.query_one(".more", Static)
        more.display = not self._collapsed and bool(remaining or self._limit > PREVIEW_LINES)
        more.update(f"▸ {remaining} · click to expand" if remaining else "▴ Show preview")
        error = self.query_one(".error", Static)
        error.display = bool(self._error)
        error.update(Text(self._error, style="red"))

    def on_click(self, event: events.Click) -> None:
        if event.widget is self.query_one(".title"):
            self._collapsed = not self._collapsed
            self._limit = PREVIEW_LINES
        elif event.widget is self.query_one(".more"):
            # Expand large diffs progressively instead of rendering a megabyte on one click.
            if self._limit == PREVIEW_LINES:
                self._limit = 500
            elif self._limit < self.preview.lines:
                self._limit += 500
            else:
                self._limit = PREVIEW_LINES
        else:
            return
        event.stop()
        self._draw()
