from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from code_agent.core.lsp.error import LspError
from code_agent.core.lsp.manager import LspManager, LspOperation
from code_agent.core.lsp.server import resolve_sandbox_path
from code_agent.core.tools.base import BaseTool, ToolResult


class LspToolParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operation: LspOperation = Field(
        description="The LSP operation to perform.",
    )
    filePath: str = Field(
        description="The relative or absolute path to the file.",
    )
    line: int = Field(
        ge=1,
        description="The line number (1-based, as shown in editors).",
    )
    character: int = Field(
        ge=1,
        description="The character offset (1-based, as shown in editors).",
    )
    query: str = Field(
        default="",
        description="Symbol search query (only used when operation is 'workspaceSymbol').",
    )


class LspTool(BaseTool):
    name = "lsp"
    description = (
        "Interact with Language Server Protocol (LSP) servers to get code intelligence features. "
        "Supported operations: goToDefinition, findReferences, hover, documentSymbol, "
        "workspaceSymbol, goToImplementation, prepareCallHierarchy, incomingCalls, outgoingCalls. "
        "Alloperations require filePath, 1-based line, and 1-based character."
    )
    params_model = LspToolParams
    input_schemas: dict[str, object] = LspToolParams.model_json_schema()

    def __init__(self, lsp_manager: LspManager) -> None:
        self._lsp_manager = lsp_manager

    async def invoke(self, params: dict[str, object]) -> ToolResult:
        validated = LspToolParams.model_validate(params)

        try:
            target = resolve_sandbox_path(validated.filePath, self._lsp_manager.workspace_root)
            if not target.exists():
                return ToolResult(
                    content=f"File not found: {validated.filePath}",
                    is_error=True,
                    error_type="lsp_position_error",
                )

            if not self._lsp_manager.has_clients(target):
                return ToolResult(
                    content=f"No LSP server available for this file type: {Path(validated.filePath).suffix}",  # noqa: E501
                    is_error=True,
                    error_type="lsp_unavailable",
                )

            result = await self._lsp_manager.run_operation(
                operation=validated.operation,
                file_path=validated.filePath,
                line=validated.line,
                character=validated.character,
                query=validated.query,
            )

            if not result:
                return ToolResult(content=f"No results found for {validated.operation.value}")

            output = json.dumps(result, ensure_ascii=False, indent=2)

            return ToolResult(content=output)
        except LspError as exc:
            return ToolResult(content=str(exc), is_error=True, error_type=exc.error_type)
