import asyncio
import logging
from asyncio import CancelledError
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from code_agent.core.bus.events import RunFinishedEvent, RunStartedEvent
from code_agent.core.compact.compactor import Compactor
from code_agent.core.config import AgentConfig
from code_agent.core.context import ExecutionContext
from code_agent.core.events.bus import EventBus, EventHandler
from code_agent.core.events.writer import EventWriter
from code_agent.core.llm.base import LlmProvider
from code_agent.core.llm.provider import AnthropicProvider
from code_agent.core.loop import AgentLoop
from code_agent.core.lsp.manager import LspManager
from code_agent.core.mcp import McpServerManager
from code_agent.core.memory.loader import load_context_file
from code_agent.core.permissions.manager import PermissionManager
from code_agent.core.runs import RUNS_DIR, new_run_id
from code_agent.core.session.model import Session
from code_agent.core.session.store import SessionStore
from code_agent.core.subagent.registry import BackgroundTaskRegistry
from code_agent.core.subagent.tools.agent_result import AgentResultTool
from code_agent.core.subagent.tools.swapn_agent import SpawnAgentTool
from code_agent.core.task import TaskManager
from code_agent.core.tools.builtin.apply_patch import ApplyPatchTool
from code_agent.core.tools.builtin.bash import BashTool
from code_agent.core.tools.builtin.lsp import LspTool
from code_agent.core.tools.builtin.note_save import NoteSaveTool
from code_agent.core.tools.builtin.read_file import ReadFileTool
from code_agent.core.tools.builtin.task_create import TaskCreateTool
from code_agent.core.tools.builtin.task_get import TaskGetTool
from code_agent.core.tools.builtin.task_list import TaskListTool
from code_agent.core.tools.builtin.task_update import TaskUpdateTool
from code_agent.core.tools.builtin.write_file import WriteFileTool
from code_agent.core.tools.registry import ToolRegistry
from code_agent.core.trace.provider import TracingProvider
from code_agent.core.trace.writer import TraceWriter
from code_agent.core.workspace import WorkSpace

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(UTC).isoformat()


@dataclass
class RunOutcome:
    status: str
    result: str
    reason: str | None


class AgentRunner:
    def __init__(
        self,
        config: AgentConfig,
        *,
        workspace: WorkSpace,
        provider: LlmProvider | None = None,
        extra_handler: list[EventHandler] | None = None,
        runs_dir: Path | None = None,
        bus: EventBus | None = None,
        trace: TraceWriter | None = None,
        permission_manager: PermissionManager | None = None,
        mcp_manager: McpServerManager | None = None,
        lsp_manager: LspManager | None = None,
    ) -> None:
        self._config = config
        self._workspace = workspace
        self._provider = provider
        self._bus = bus
        self._extra_handler: list[EventHandler] = extra_handler or []
        self._runs_dir = runs_dir or RUNS_DIR
        self._trace = trace
        self._permission_manager = permission_manager
        self._mcp_manager = mcp_manager
        self._lsp_manager = lsp_manager
        self._task_registry = BackgroundTaskRegistry()

    def _build_registry(
        self,
        task_manager: TaskManager,
        *,
        session: Session | None = None,
        store: SessionStore | None = None,
        run_id: str | None = None,
        provider: LlmProvider | None = None,
        bus: EventBus | None = None,
        child_run_dir: Path | None = None,
        session_id: str = "",
        tool_whitelist: list[str] | None = None,
    ) -> ToolRegistry:
        allowed: set[str] | None = set(tool_whitelist) if tool_whitelist else None

        def _ok(name: str) -> bool:
            return allowed is None or name in allowed

        registry = ToolRegistry()

        for t in [
            ReadFileTool(workspace=self._workspace, lsp_manager=self._lsp_manager),
            BashTool(workspace=self._workspace),
            WriteFileTool(workspace=self._workspace, lsp_manager=self._lsp_manager),
        ]:
            if _ok(t.name):
                registry.register(t)

        if self._lsp_manager is not None and self._config.lsp.enabled and _ok("lsp"):
            registry.register(LspTool(workspace=self._workspace, lsp_manager=self._lsp_manager))

        for t in [
            TaskCreateTool(task_manager),
            TaskUpdateTool(task_manager),
            TaskListTool(task_manager),
            TaskGetTool(task_manager),
        ]:
            if _ok(t.name):
                registry.register(t)

        if session is not None and store is not None and run_id is not None:
            note_tool = NoteSaveTool(store, session.id, run_id)
            if _ok(note_tool.name):
                registry.register(note_tool)

        if provider is not None and bus is not None and run_id is not None:
            runs_dir = child_run_dir or self._runs_dir
            if _ok("spawn_agent"):
                registry.register(
                    SpawnAgentTool(
                        workspace=self._workspace,
                        provider=provider,
                        parent_bus=bus,
                        parent_run_id=run_id,
                        permission_manager=self._permission_manager,
                        max_steps=self._config.loop.max_steps,
                        task_registry=self._task_registry,
                        runs_dir=runs_dir,
                        session_id=session_id,
                        lsp_manager=self._lsp_manager,
                        lsp_enabled=self._config.lsp.enabled,
                        depth=0,
                    )
                )

            if _ok("agent_result"):
                registry.register(AgentResultTool(task_registry=self._task_registry))

        # add mcp tool
        if self._mcp_manager is not None:
            for mcp_tool in self._mcp_manager.get_tools():
                if _ok(mcp_tool.name):
                    registry.register(mcp_tool)

        return registry

    async def run(
        self,
        goal: str,
        *,
        run_id: str | None = None,
        session: Session | None = None,
        store: SessionStore | None = None,
    ) -> RunOutcome:
        return await self.run_and_capture(goal=goal, run_id=run_id, session=session, store=store)

    async def run_and_capture(
        self,
        goal: str,
        run_id: str | None = None,
        session: Session | None = None,
        store: SessionStore | None = None,
        system_prompt_override: str | None = None,
        tool_whitelist: list[str] | None = None,
    ) -> RunOutcome:
        run_id = run_id or new_run_id()

        if session is not None and store is not None:
            run_path = store.runs_dir(session.id) / run_id
            history = store.read_messages(session.id)
            notes = store.read_notes(session.id)
        else:
            run_path = self._runs_dir / run_id
            history = [{"role": "user", "content": goal}]
            notes = ""

        run_path.mkdir(parents=True, exist_ok=True)
        global_ctx = load_context_file(Path.home() / ".agent" / "context.md")
        project_ctx = load_context_file(self._workspace.root / ".agent" / "context.md")

        task_manager = TaskManager(run_path / ".tasks")

        bus = self._bus if self._bus is not None else EventBus()
        for handler in self._extra_handler:
            bus.subscribe(handler)

        context = ExecutionContext(
            run_id=run_id,
            goal=goal,
            max_steps=self._config.loop.max_steps,
            workspace_dir=str(self._workspace.root),
            prefill_messages=history,
            session_notes=notes,
            global_context=global_ctx,
            project_context=project_ctx,
            system_prompt_override=system_prompt_override,
        )

        prefill_len = len(history)

        async with EventWriter(run_path / "events.jsonl") as writer:
            bus.subscribe(writer.handle)

            await bus.publish(RunStartedEvent(run_id=run_id, goal=goal, ts=_now()))

            cancelled = False
            try:
                provider = self._provider or AnthropicProvider(self._config.llm.default_model)
                if self._trace is not None:
                    provider = TracingProvider(
                        provider,
                        self._trace,
                        include_payload=self._config.trace.include_llm_payload,
                    )

                session_dir = (
                    store.session_dir(session.id)
                    if session is not None and store is not None
                    else run_path
                )
                session_id_str = session.id if session is not None else ""
                child_run_dir = (
                    store.runs_dir(session.id)
                    if session is not None and store is not None
                    else self._runs_dir
                )

                registry = self._build_registry(
                    task_manager=task_manager,
                    session=session,
                    store=store,
                    run_id=run_id,
                    provider=provider,
                    bus=bus,
                    child_run_dir=child_run_dir,
                    session_id=session_id_str,
                    tool_whitelist=tool_whitelist,
                )

                compactor = Compactor(bus, session_dir, session_id_str)

                loop = AgentLoop(
                    provider=provider,
                    bus=bus,
                    registry=registry,
                    permission_manager=self._permission_manager,
                    session_id=session.id if session is not None else "",
                    compactor=compactor,
                    compact_threshold=self._config.compaction.auto_threshold,
                )

                await loop.run(context)
            except CancelledError:
                cancelled = True
                if not context.is_done():
                    context.mark_failed("cancelled")
            except Exception:
                logger.exception("agent run failed run_id=%s step=%d", run_id, context.step)

                if not context.is_done():
                    context.mark_failed("llm_error")

            await bus.publish(
                RunFinishedEvent(
                    run_id=run_id,
                    status=context.status,
                    reason=context.reason,
                    steps=context.step,
                    ts=_now(),
                )
            )

        if session is not None and store is not None:
            store.append_messages(
                session_id=session.id, messages=context.messages[prefill_len:], run_id=run_id
            )

        if cancelled:
            raise asyncio.CancelledError()

        return RunOutcome(status=context.status, result=context.result, reason=context.reason)
