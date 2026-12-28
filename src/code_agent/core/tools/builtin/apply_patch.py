import asyncio
import logging
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from code_agent.core.tools.base import BaseTool, ToolResult
from code_agent.core.tools.patch import (
    PatchEngine,
    PatchError,
    PatchParser,
    PatchPlan,
)

logger = logging.getLogger(__name__)


class ApplyPatchParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    patch: str = Field(
        min_length=1,
        max_length=1_048_576,
        description=(
            "Patch text beginning with '*** Begin Patch' and ending with '*** End Patch'."
        ),
    )


class ApplyPatchTool(BaseTool):
    name = "apply_patch"

    description = (
        "Create, update, move or delete UTF-8 text files using a patch. "
        "Prefer this tool for editing existing source files. "
        "Read the current file before modifying it. "
        "All paths must be relative to the workspace. "
        "Each update hunk must start with @@ on its own line. "
        "Prefix unchanged context lines with a space, "
        "removed lines with '-', and added lines with '+'. "
        "Provide enough context to uniquely identify each change. "
        "Write hunks in file order with no overlapping context. "
        "Use one operation per file. "
        "Move by writing *** Move to: new_path immediately after *** Update File: old_path. "
        "The target must not exist. Hunks are optional when moving. "
        "Put *** End of File after the last hunk to anchor it at file end. "
        "Inspect the workspace if rollback is incomplete. "
        "For Add File, prefix every content line with '+'. "
        "If a patch fails, read the current file and correct the patch. "
        "Do not retry the same failed patch.\n\n"
        "Example:\n"
        "*** Begin Patch\n"
        "*** Update File: main.py\n"
        "@@\n"
        " def hello():\n"
        '-    print("hello")\n'
        '+    print("hello world")\n'
        "*** Add File: example.py\n"
        '+print("example")\n'
        "*** Delete File: obsolete.py\n"
        "*** End Patch"
    )

    params_model = ApplyPatchParams

    input_schemas: dict[str, object] = ApplyPatchParams.model_json_schema()

    def __init__(self, root: Path | None = None) -> None:
        self._engine = PatchEngine(root if root is not None else Path.cwd())

    def _prepare(self, patch_text: str) -> PatchPlan:
        parser = PatchParser(patch_text)

        patch = parser.parse()

        return self._engine.prepare(patch)

    async def invoke(
        self,
        params: dict[str, object],
    ) -> ToolResult:
        try:
            validated = self.params_model.model_validate(params)

            plan = await asyncio.to_thread(
                self._prepare,
                validated.patch,
            )

            # 第一阶段提交过程保持同步，避免工具超时后
            # 后台线程继续执行文件修改。
            result = self._engine.commit(plan)

            return ToolResult(content=result.summary())

        except ValidationError as exc:
            return ToolResult(
                content=f"Invalid apply_patch parameters: {exc}",
                is_error=True,
                error_type="validation_error",
            )

        except PatchError as exc:
            return ToolResult(
                content=str(exc),
                is_error=True,
                error_type=exc.error_type,
            )

        except (OSError, UnicodeError) as exc:
            return ToolResult(
                content=f"Patch I/O error: {exc}",
                is_error=True,
                error_type="patch_io_error",
            )

        except Exception as exc:
            logger.exception("Unexpected apply_patch failure")

            return ToolResult(
                content=(
                    f"Unexpected patch failure: {exc}. Inspect the workspace before retrying."
                ),
                is_error=True,
                error_type="patch_internal_error",
            )
