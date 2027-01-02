from code_agent.core.tools.patch.errors import PatchParseError
from code_agent.core.tools.patch.models import (
    AddFile,
    DeleteFile,
    Hunk,
    Patch,
    PatchOperation,
    UpdateFile,
)

_BEGIN = "*** Begin Patch"
_END = "*** End Patch"

_ADD = "*** Add File: "
_DELETE = "*** Delete File: "
_UPDATE = "*** Update File: "

_HUNK = "@@"
_MOVE = "*** Move to: "
_EOF = "*** End of File"

_MAX_PATCH_BYTES = 1 * 1024 * 1024
_MAX_FILES = 50
_MAX_HUNKS = 200


class PatchParser:
    """将 Patch 文本解析成结构化操作。"""

    def __init__(self, patch: str) -> None:
        if len(patch.encode("utf-8")) > _MAX_PATCH_BYTES:
            raise PatchParseError("Patch exceeds the 1 MB limit.")

        if "\x00" in patch:
            raise PatchParseError("Patch contains a NUL character.")

        normalized = patch.replace("\r\n", "\n")

        if "\r" in normalized:
            raise PatchParseError("Unsupported carriage return.")

        self._lines = normalized.rstrip("\n").split("\n")
        self._index = 0
        self._hunk_count = 0

    def parse(self) -> Patch:
        self._expect(_BEGIN)

        operations: list[PatchOperation] = []

        while not self._at_end():
            line = self._peek()

            if line == _END:
                break

            if len(operations) >= _MAX_FILES:
                raise self._error("Too many file operations.")

            if line.startswith(_ADD):
                operations.append(self._parse_add_file())

            elif line.startswith(_DELETE):
                operations.append(self._parse_delete_file())

            elif line.startswith(_UPDATE):
                operations.append(self._parse_update_file())

            else:
                raise self._error(f"Unexpected patch instruction: {line!r}")

        self._expect(_END)

        if not self._at_end():
            raise self._error("Unexpected content after End Patch.")

        if not operations:
            raise PatchParseError("Patch contains no operations.")

        return Patch(operations=tuple(operations))

    def _parse_add_file(self) -> AddFile:
        path = self._parse_path(_ADD)

        content: list[str] = []

        while not self._at_end():
            line = self._peek()

            if line.startswith("*** "):
                break

            if not line.startswith("+"):
                raise self._error("Every line in Add File must start with '+'.")

            content.append(self._consume()[1:])

        text = "\n".join(content)

        if content:
            text += "\n"

        return AddFile(
            path=path,
            content=text,
        )

    def _parse_delete_file(self) -> DeleteFile:
        path = self._parse_path(_DELETE)

        return DeleteFile(path=path)

    def _parse_update_file(self) -> UpdateFile:
        path = self._parse_path(_UPDATE)

        move_to = None
        if not self._at_end() and self._peek().startswith(_MOVE):
            move_to = self._parse_path(_MOVE)
            if move_to == path:
                raise self._error("Move source and target must differ.")

        hunks: list[Hunk] = []

        while not self._at_end():
            line = self._peek()

            if line.startswith("*** "):
                break

            if hunks and hunks[-1].end_of_file:
                raise self._error("No hunks allowed after End of File.")

            if line != _HUNK:
                raise self._error("Expected '@@' before an update hunk.")

            if self._hunk_count >= _MAX_HUNKS:
                raise self._error("Too many hunks.")

            hunks.append(self._parse_hunk())
            self._hunk_count += 1

        if not hunks and move_to is None:
            raise self._error(f"Update File has no hunks: {path}")

        return UpdateFile(
            path=path,
            hunks=tuple(hunks),
            move_to=move_to,
        )

    def _parse_hunk(self) -> Hunk:
        self._expect(_HUNK)

        old_lines: list[str] = []
        new_lines: list[str] = []
        raw_lines: list[str] = []
        end_of_file = False

        while not self._at_end():
            line = self._peek()

            if line == _EOF:
                self._consume()
                end_of_file = True
                break

            if line == _HUNK or line.startswith("*** "):
                break

            if not line:
                raise self._error("Empty lines must have a prefix: ' ', '+' or '-'.")

            prefix = line[0]
            content = line[1:]

            if prefix == " ":
                old_lines.append(content)
                new_lines.append(content)

            elif prefix == "-":
                old_lines.append(content)

            elif prefix == "+":
                new_lines.append(content)

            else:
                raise self._error(f"Invalid hunk line prefix: {prefix!r}")

            raw_lines.append(self._consume())

        if not old_lines:
            raise self._error("Update hunk requires at least one context or removal line.")

        if old_lines == new_lines:
            raise self._error("Hunk does not contain any changes.")

        return Hunk(
            old_lines=tuple(old_lines),
            new_lines=tuple(new_lines),
            lines=tuple(raw_lines),
            end_of_file=end_of_file,
        )

    def _parse_path(self, prefix: str) -> str:
        line = self._consume()

        path = line[len(prefix) :]

        if not path or path != path.strip():
            raise self._error("Invalid or empty file path.")

        return path

    def _peek(self) -> str:
        if self._at_end():
            raise self._error("Unexpected end of patch.")

        return self._lines[self._index]

    def _consume(self) -> str:
        line = self._peek()

        self._index += 1

        return line

    def _expect(self, expected: str) -> None:
        actual = self._peek()

        if actual != expected:
            raise self._error(f"Expected {expected!r}, got {actual!r}.")

        self._consume()

    def _at_end(self) -> bool:
        return self._index >= len(self._lines)

    def _error(self, message: str) -> PatchParseError:
        return PatchParseError(f"Patch line {self._index + 1}: {message}")
