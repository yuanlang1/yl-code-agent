from __future__ import annotations

from typing import Any


class LspError(Exception):
    """所有 LSP 异常基类。携带独立的 error_type 避免触发 invoke_tool 的 runtime_error 重试。"""

    error_type: str = "lsp_error"

    def __init__(self, message: str, *, error_type: str | None = None) -> None:
        super().__init__(message)
        if error_type is not None:
            self.error_type = error_type


class LspUnavailableError(LspError):
    """Language Server 未安装、启动失败或已关闭。"""

    error_type = "lsp_unavailable"


class LspTimeoutError(LspError):
    """初始化或请求超时。"""

    error_type = "lsp_timeout"


class LspProtocolError(LspError):
    """传输帧损坏或协议格式非法。"""

    error_type = "lsp_protocol_error"


class LspResponseError(LspError):
    """Language Server 返回了 JSON-RPC error 对象。"""

    error_type = "lsp_server_error"

    def __init__(self, message: str, code: int, data: Any = None) -> None:
        super().__init__(f"{message} (code={code})")
        self.code = code
        self.data = data


class LspPositionError(LspError):
    """文件越界、非 Python 文件、行列越界或找不到指定符号。"""

    error_type = "lsp_position_error"
