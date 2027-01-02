from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WorkSpace:
    root: Path

    @classmethod
    def from_raw(cls, raw_dir: str | Path) -> WorkSpace:
        if not str(raw_dir).strip():
            raise ValueError("workspace_dir cannot be empty")
        root = Path(raw_dir).expanduser().resolve()
        if not root.exists():
            raise ValueError(f"workspace directory does not exist: {root}")
        if not root.is_dir():
            raise ValueError(f"workspace path is not a directory: {root}")

        return cls(root=root)

    def resolve_path(self, user_path: str | Path) -> Path:
        raw = Path(user_path)
        candidate = (raw if raw.is_absolute() else (self.root / raw)).resolve()

        if not self.contains(candidate):
            raise PermissionError(f"Path '{user_path}' escapes workspace '{self.root}'")

        return candidate

    def contains(self, path: Path) -> bool:
        resolved = path.resolve()

        return resolved == self.root or self.root in resolved.parents

    def display_path(self, path: Path) -> str:
        resolved = path.resolve()
        try:
            rel = resolved.relative_to(self.root)
            return "." if str(rel) == "." else str(rel)
        except ValueError:
            return str(resolved)
