class PatchError(Exception):
    """所有 Patch 异常的基类。"""

    error_type = "patch_error"


class PatchParseError(PatchError):
    """补丁语法错误。"""

    error_type = "patch_parse_error"


class PatchContextError(PatchError):
    """无法找到指定的上下文。"""

    error_type = "patch_context_error"


class PatchAmbiguousError(PatchError):
    """存在多个匹配位置。"""

    error_type = "patch_ambiguous_error"


class PatchPathError(PatchError):
    """文件路径不合法。"""

    error_type = "patch_path_error"


class PatchConflictError(PatchError):
    """文件操作发生冲突。"""

    error_type = "patch_conflict_error"


class PatchIOError(PatchError):
    """文件读写异常。"""

    error_type = "patch_io_error"


class PatchRollbackError(PatchError):
    """提交失败，且有文件未能恢复。"""

    error_type = "patch_rollback_error"
