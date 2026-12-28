from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from code_agent.core.tools.base import BaseTool, ToolResult
from code_agent.core.tools.patch.errors import PatchPathError
from code_agent.core.tools.patch.locks import FILE_LOCKS
from code_agent.core.tools.patch.paths import resolve_workspace_path

_MAX_BYTES = 1 * 1024 * 1024  # 1 MB


class WriteFileParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(
        description="Relative path to the file (relative to current working directory)."
    )
    content: str = Field(description="Text content to write.")


class WriteFileTool(BaseTool):
    name = "write_file"
    description = (
        "Write text content to a file, creating it (and any parent directories) if it "
        "does not exist, or overwriting it if it does. "
        "Path must be relative to the current working directory. "
        "Content size is limited to 1 MB."
    )
    params_model = WriteFileParams
    input_schemas: dict[str, object] = params_model.model_json_schema()

    async def invoke(self, params: dict[str, object]) -> ToolResult:
        validated = self.params_model.model_validate(params)
        path_str = validated.path
        content = validated.content

        encoded = content.encode("utf-8")
        if len(encoded) > _MAX_BYTES:
            return ToolResult(
                content=f"Content too large: {len(encoded)} bytes (limit 1 MB)",
                is_error=True,
                error_type="file_size_error",
            )

        root = Path.cwd().resolve()
        try:
            path = resolve_workspace_path(root, path_str)
            with FILE_LOCKS.acquire([path]):
                if resolve_workspace_path(root, path_str) != path:
                    raise PatchPathError(f"Target changed: {path_str}")
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(encoded)
        except (PatchPathError, OSError) as exc:
            return ToolResult(content=str(exc), is_error=True, error_type="file_io_error")

        return ToolResult(content=f"wrote {len(encoded)} bytes to {path_str}")
