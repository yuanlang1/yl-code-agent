from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Hunk:
    """一个代码修改块。"""

    old_lines: tuple[str, ...]
    new_lines: tuple[str, ...]
    end_of_file: bool = False
    lines: tuple[str, ...] = ()

    @property
    def additions(self) -> int:
        if not self.lines:
            return len(self.new_lines)
        return sum(line.startswith("+") for line in self.lines)

    @property
    def deletions(self) -> int:
        if not self.lines:
            return len(self.old_lines)
        return sum(line.startswith("-") for line in self.lines)


@dataclass(frozen=True)
class AddFile:
    """新增文件操作。"""

    path: str
    content: str


@dataclass(frozen=True)
class DeleteFile:
    """删除文件操作。"""

    path: str


@dataclass(frozen=True)
class UpdateFile:
    """修改文件操作。"""

    path: str
    hunks: tuple[Hunk, ...] = ()
    move_to: str | None = None


type PatchOperation = AddFile | DeleteFile | UpdateFile


@dataclass(frozen=True)
class Patch:
    """一个完整的补丁。"""

    operations: tuple[PatchOperation, ...]


@dataclass(frozen=True)
class FileChange:
    """已经完成预检查，等待写入的文件变更。"""

    path: Path

    operation: PatchOperation

    original: bytes | None

    updated: bytes | None

    mode: int | None = None


@dataclass(frozen=True)
class PatchPlan:
    """经过完整预检查的文件操作计划。"""

    changes: tuple[FileChange, ...]
    operations: tuple[PatchOperation, ...] = ()


@dataclass
class PatchResult:
    """Patch 执行结果。"""

    added: list[str] = field(default_factory=list)

    updated: list[str] = field(default_factory=list)

    deleted: list[str] = field(default_factory=list)

    moved: list[tuple[str, str]] = field(default_factory=list)
    additions: int = 0
    deletions: int = 0

    @property
    def files_changed(self) -> int:
        return len(self.added) + len(self.updated) + len(self.deleted) + len(self.moved)

    def summary(self) -> str:
        lines = [
            "Successfully applied patch.",
            f"{self.files_changed} file(s) changed, +{self.additions} -{self.deletions}",
        ]

        for path in self.added:
            lines.append(f"A {path}")

        for path in self.updated:
            lines.append(f"M {path}")

        for path in self.deleted:
            lines.append(f"D {path}")

        for source, target in self.moved:
            lines.append(f"R {source} -> {target}")

        return "\n".join(lines)
