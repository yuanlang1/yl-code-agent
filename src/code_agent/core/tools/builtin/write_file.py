from pydantic import BaseModel, ConfigDict, Field

from code_agent.core.lsp.manager import LspManager
from code_agent.core.tools.base import BaseTool, ToolResult
from code_agent.core.workspace import WorkSpace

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

    def __init__(self, workspace: WorkSpace, lsp_manager: LspManager | None = None) -> None:
        self._workspace = workspace
        self._lsp_manager = lsp_manager

    async def invoke(self, params: dict[str, object]) -> ToolResult:
        validated = WriteFileParams.model_validate(params)
        content = validated.content

        encoded = content.encode("utf-8")
        if len(encoded) > _MAX_BYTES:
            return ToolResult(
                content=f"content too large: {len(encoded)} bytes (limit 1MB)",
                is_error=True,
                error_type="runtime_error",
            )

        path = self._workspace.resolve_path(validated.path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

        display = self._workspace.display_path(path)
        output = f"wrote {len(encoded)} bytes to {display}"

        if self._lsp_manager is not None:
            diag_report = await self._lsp_manager.collect_edit_diagnostic(
                [path], workspace_root=self._workspace.root
            )
            if diag_report:
                output += f"\n\n{diag_report}"

        return ToolResult(content=output)
