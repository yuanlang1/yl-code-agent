from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from code_agent.core.lsp.error import LspPositionError

PYTHON_EXTENSIONS: tuple[str, ...] = (".py", ".pyi")

PYTHON_ROOT_MARKERS: tuple[str, ...] = (
    "pyproject.toml",
    "pyrightconfig.json",
    "uv.lock",
    "setup.py",
    "setup.cfg",
    "requirements.txt",
    "Pipfile",
)

EXTENSION_LANGUAGE_IDS: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
}


@dataclass
class LspServerSpec:
    id: str
    extensions: tuple[str, ...]
    command: str
    args: tuple[str, ...]
    root_markers: tuple[str, ...]


def make_python_server_spec(command: str, args: list[str]) -> LspServerSpec:
    return LspServerSpec(
        id="basedpyright",
        extensions=PYTHON_EXTENSIONS,
        command=command,
        args=tuple(args),
        root_markers=PYTHON_ROOT_MARKERS,
    )


def resolve_sandbox_path(file_path: Path | str, workspace_root: Path) -> Path:
    root = workspace_root.resolve()
    raw = Path(file_path)

    resolved = (raw if raw.is_absolute() else (root / raw)).resolve()

    if resolved != root and root not in resolved.parents:
        raise LspPositionError(f"Path '{file_path}' is outside workspace root '{root}'")

    return resolved


def find_nearest_root(
    file_path: Path, workspace_root: Path, markers: tuple[str, ...] = PYTHON_ROOT_MARKERS
) -> Path:
    root = workspace_root.resolve()
    current = file_path.resolve()

    if not current.is_dir():
        current = current.parent

    while True:
        if any((current / marker).exists() for marker in markers):
            return current

        if current == root or current.parent == current:
            return root

        if root not in current.parents:
            return root

        current = current.parent


def path_to_uri(path: Path) -> str:
    return path.resolve().as_uri()


def uri_to_path(uri: str) -> Path:
    parsed = urlparse(uri)
    raw_path = unquote(parsed.path)
    if os.name == "nt" and raw_path.startswith("/") and len(raw_path) > 2 and raw_path[2] == ":":
        raw_path = raw_path[1:]

    return Path(raw_path).resolve()
