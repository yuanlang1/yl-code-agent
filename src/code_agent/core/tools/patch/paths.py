from pathlib import Path

from code_agent.core.tools.patch.errors import PatchPathError


def resolve_workspace_path(root: Path, raw_path: str) -> Path:
    if not raw_path or "\x00" in raw_path:
        raise PatchPathError("Invalid file path.")

    relative = Path(raw_path)

    if relative.is_absolute():
        raise PatchPathError(f"Absolute paths are not allowed: {raw_path}")

    if ".." in relative.parts:
        raise PatchPathError(f"Path traversal is not allowed: {raw_path}")

    if not relative.parts:
        raise PatchPathError("A file path is required.")

    current = root

    for index, part in enumerate(relative.parts):
        current = current / part

        if current.is_symlink():
            raise PatchPathError(f"Symbolic links are not allowed: {raw_path}")

        is_parent = index < len(relative.parts) - 1

        if is_parent and current.exists() and not current.is_dir():
            raise PatchPathError(f"Parent is not a directory: {current}")

    target = current.resolve()

    if not target.is_relative_to(root):
        raise PatchPathError(f"Path outside workspace: {raw_path}")

    return target
