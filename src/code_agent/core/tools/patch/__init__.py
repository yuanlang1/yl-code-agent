from code_agent.core.tools.patch.engine import PatchEngine
from code_agent.core.tools.patch.errors import (
    PatchAmbiguousError,
    PatchConflictError,
    PatchContextError,
    PatchError,
    PatchIOError,
    PatchParseError,
    PatchPathError,
    PatchRollbackError,
)
from code_agent.core.tools.patch.locks import FILE_LOCKS, FileLockManager
from code_agent.core.tools.patch.matcher import ContextMatcher, SourceLine
from code_agent.core.tools.patch.models import (
    AddFile,
    DeleteFile,
    FileChange,
    Hunk,
    Patch,
    PatchOperation,
    PatchPlan,
    PatchResult,
    UpdateFile,
)
from code_agent.core.tools.patch.parser import PatchParser

__all__ = [
    "PatchRollbackError",
    "FILE_LOCKS",
    "FileLockManager",
    "SourceLine",
    "PatchEngine",
    "PatchParser",
    "ContextMatcher",
    "PatchError",
    "PatchParseError",
    "PatchContextError",
    "PatchAmbiguousError",
    "PatchConflictError",
    "PatchPathError",
    "PatchIOError",
    "Patch",
    "PatchOperation",
    "PatchPlan",
    "PatchResult",
    "FileChange",
    "Hunk",
    "AddFile",
    "DeleteFile",
    "UpdateFile",
]
