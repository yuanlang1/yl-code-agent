import codecs
import logging
import os
import stat
import tempfile
from dataclasses import replace
from pathlib import Path

from code_agent.core.tools.patch.errors import (
    PatchAmbiguousError,
    PatchConflictError,
    PatchContextError,
    PatchError,
    PatchIOError,
    PatchPathError,
    PatchRollbackError,
)
from code_agent.core.tools.patch.locks import FILE_LOCKS, path_key
from code_agent.core.tools.patch.matcher import ContextMatcher
from code_agent.core.tools.patch.models import (
    AddFile,
    DeleteFile,
    FileChange,
    Patch,
    PatchOperation,
    PatchPlan,
    PatchResult,
    UpdateFile,
)
from code_agent.core.tools.patch.paths import resolve_workspace_path

_MAX_FILE_BYTES = 1 * 1024 * 1024

logger = logging.getLogger(__name__)


class PatchEngine:
    """负责补丁预检查和文件提交。"""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve(strict=True)

        if not self._root.is_dir():
            raise PatchPathError(f"Workspace root is not a directory: {root}")

        self._matcher = ContextMatcher()

    def apply(self, patch: Patch) -> PatchResult:
        plan = self.prepare(patch)

        return self.commit(plan)

    def prepare(self, patch: Patch) -> PatchPlan:
        """预检查所有路径，将移动拆成创建目标和删除源文件。"""
        changes: list[FileChange] = []
        seen: set[tuple[str, ...]] = set()

        def reserve(name: str) -> Path:
            path = self._resolve_path(name)
            key = path_key(path.relative_to(self._root))
            for previous in seen:
                length = min(len(previous), len(key))
                if previous[:length] == key[:length]:
                    raise PatchConflictError(f"Duplicate or conflicting file paths: {name}")
            seen.add(key)
            return path

        for operation in patch.operations:
            try:
                path = reserve(operation.path)
                change = self._prepare_change(path, operation)
                if isinstance(operation, UpdateFile) and operation.move_to is not None:
                    target = reserve(operation.move_to)
                    if target.exists():
                        raise PatchConflictError(f"Move target already exists: {operation.move_to}")
                    data = self._updated_content(change)
                    changes.append(
                        FileChange(
                            path=target,
                            operation=AddFile(operation.move_to, data.decode("utf-8")),
                            original=None,
                            updated=data,
                            mode=change.mode,
                        )
                    )
                    change = replace(change, operation=DeleteFile(operation.path), updated=None)
                changes.append(change)
            except OSError as exc:
                raise PatchIOError(f"Failed to prepare {operation.path}: {exc}") from exc

        if not changes:
            raise PatchConflictError("Patch contains no changes.")
        return PatchPlan(tuple(changes), patch.operations)

    def commit(self, plan: PatchPlan) -> PatchResult:
        """持有全部路径锁直到提交或回滚完成。"""
        result = self._build_result(plan)
        completed: list[FileChange] = []
        created_dirs: list[Path] = []
        with FILE_LOCKS.acquire(change.path for change in plan.changes):
            try:
                for change in plan.changes:
                    self._verify_snapshot(change)
                for change in plan.changes:
                    self._verify_snapshot(change)
                    self._apply_change(change, created_dirs)
                    completed.append(change)
            except Exception as exc:
                errors = self._rollback(completed, created_dirs)
                if errors:
                    raise PatchRollbackError(
                        f"Patch failed: {exc}. Rollback incomplete. Inspect workspace:\n"
                        + "\n".join(errors)
                    ) from exc
                if not completed and isinstance(exc, PatchError):
                    raise
                raise PatchIOError(
                    f"Patch failed: {exc}. Rolled back {len(completed)} file operation(s)."
                ) from exc
        return result

    def _apply_change(self, change: FileChange, created_dirs: list[Path]) -> None:
        if change.updated is None:
            change.path.unlink()
            return

        parent = self._root
        for part in change.path.parent.relative_to(self._root).parts:
            parent = parent / part
            if not parent.exists():
                try:
                    parent.mkdir()
                except FileExistsError:
                    pass
                else:
                    created_dirs.append(parent)
            if parent.is_symlink() or not parent.is_dir():
                raise PatchPathError(f"Invalid parent directory: {parent}")

        self._write_atomic(
            path=change.path,
            content=change.updated,
            mode=change.mode,
            create=change.original is None,
        )

    def _rollback(self, completed: list[FileChange], created_dirs: list[Path]) -> list[str]:
        errors: list[str] = []
        for change in reversed(completed):
            try:
                inverse = replace(change, original=change.updated, updated=change.original)
                # 只恢复仍然属于本次提交的版本，避免覆盖外部编辑。
                self._verify_snapshot(inverse)
                self._apply_change(inverse, created_dirs)
            except Exception as exc:
                errors.append(f"{change.operation.path}: {exc}")

        for directory in reversed(created_dirs):
            try:
                self._resolve_path(str(directory.relative_to(self._root)))
                directory.rmdir()
            except FileNotFoundError:
                continue
            except (OSError, PatchPathError) as exc:
                errors.append(f"Could not remove directory {directory}: {exc}")
        return errors

    def _build_result(self, plan: PatchPlan) -> PatchResult:
        result = PatchResult()
        changes = {change.operation.path: change for change in plan.changes}
        operations = plan.operations or tuple(change.operation for change in plan.changes)
        for operation in operations:
            if isinstance(operation, AddFile):
                result.added.append(operation.path)
                result.additions += len(operation.content.splitlines())
            elif isinstance(operation, DeleteFile):
                result.deleted.append(operation.path)
                data = changes[operation.path].original or b""
                result.deletions += len(data.decode("utf-8-sig").splitlines())
            else:
                if operation.move_to is not None:
                    result.moved.append((operation.path, operation.move_to))
                else:
                    result.updated.append(operation.path)
                result.additions += sum(h.additions for h in operation.hunks)
                result.deletions += sum(h.deletions for h in operation.hunks)
        return result

    def _prepare_change(
        self,
        path: Path,
        operation: PatchOperation,
    ) -> FileChange:
        if isinstance(operation, AddFile):
            if path.exists():
                raise PatchConflictError(f"File already exists: {operation.path}")

            updated = self._encode(
                operation.content,
                operation.path,
            )

            return FileChange(
                path=path,
                operation=operation,
                original=None,
                updated=updated,
                mode=0o600,
            )

        if not path.is_file():
            raise PatchConflictError(
                f"File does not exist or is not a regular file: {operation.path}"
            )

        original = self._read_bytes(path)

        content = self._decode(
            original,
            operation.path,
        )

        mode = stat.S_IMODE(path.stat().st_mode) & 0o777

        if isinstance(operation, DeleteFile):
            return FileChange(
                path=path,
                operation=operation,
                original=original,
                updated=None,
                mode=mode,
            )

        has_bom = original.startswith(codecs.BOM_UTF8)
        if has_bom:
            content = content.removeprefix("\ufeff")

        try:
            updated_text = self._matcher.apply(
                content=content,
                hunks=operation.hunks,
            )

        except (PatchContextError, PatchAmbiguousError) as exc:
            raise type(exc)(f"{operation.path}: {exc}") from exc

        if has_bom:
            updated_text = "\ufeff" + updated_text
        updated = self._encode(
            updated_text,
            operation.path,
        )

        if updated == original and operation.move_to is None:
            raise PatchConflictError(f"Patch produces no changes: {operation.path}")

        return FileChange(
            path=path,
            operation=operation,
            original=original,
            updated=updated,
            mode=mode,
        )

    def _resolve_path(self, raw_path: str) -> Path:
        return resolve_workspace_path(self._root, raw_path)

    def _verify_snapshot(self, change: FileChange) -> None:
        path = self._resolve_path(change.operation.path)

        if path != change.path:
            raise PatchConflictError(f"Target path changed: {change.operation.path}")

        if change.original is None:
            if path.exists():
                raise PatchConflictError(
                    f"File was created by another operation: {change.operation.path}"
                )

            return

        if not path.is_file():
            raise PatchConflictError(f"File was removed: {change.operation.path}")

        current = self._read_bytes(path)

        if current != change.original:
            raise PatchConflictError(
                f"File changed after preparation: "
                f"{change.operation.path}. "
                "Read the file again before retrying."
            )

        current_mode = stat.S_IMODE(path.stat().st_mode) & 0o777

        if current_mode != change.mode:
            raise PatchConflictError(f"File permissions changed: {change.operation.path}")

    def _read_bytes(self, path: Path) -> bytes:
        with path.open("rb") as file:
            data = file.read(_MAX_FILE_BYTES + 1)

        if len(data) > _MAX_FILE_BYTES:
            raise PatchIOError(f"File exceeds the 1 MB limit: {path}")

        return data

    def _decode(self, data: bytes, path: str) -> str:
        if b"\x00" in data:
            raise PatchIOError(f"Binary files are not supported: {path}")

        try:
            return data.decode("utf-8")

        except UnicodeDecodeError as exc:
            raise PatchIOError(f"File is not valid UTF-8: {path}") from exc

    def _encode(self, content: str, path: str) -> bytes:
        if "\x00" in content:
            raise PatchIOError(f"NUL characters are not supported: {path}")

        data = content.encode("utf-8")

        if len(data) > _MAX_FILE_BYTES:
            raise PatchIOError(f"Updated file exceeds the 1 MB limit: {path}")

        return data

    def _updated_content(self, change: FileChange) -> bytes:
        if change.updated is None:
            raise PatchConflictError(f"Missing updated content: {change.operation.path}")

        return change.updated

    def _write_atomic(
        self,
        path: Path,
        content: bytes,
        mode: int | None,
        create: bool,
    ) -> None:

        temporary_path: Path | None = None

        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=path.parent,
                prefix=".apply_patch_",
                delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)

                temporary.write(content)

                temporary.flush()

                os.fsync(temporary.fileno())

            temporary_path.chmod(mode if mode is not None else 0o600)

            if create:
                # link 要求目标不存在，避免覆盖并发创建的文件。
                os.link(temporary_path, path)

            else:
                os.replace(temporary_path, path)
                temporary_path = None

        finally:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning(
                        "Cannot clean up patch temp file %s", temporary_path, exc_info=True
                    )
