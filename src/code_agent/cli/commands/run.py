from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import Any

from code_agent.core.config import AgentConfig
from code_agent.core.transport.socket_client import IpcError, SocketClient

_DECISION_MAP: dict[str, str] = {
    "y": "allow_once",
    "yes": "allow_once",
    "1": "allow_once",
    "a": "always_allow",
    "always": "always_allow",
    "2": "always_allow",
    "n": "deny_once",
    "no": "deny_once",
    "3": "deny_once",
    "d": "always_deny",
    "4": "always_deny",
}


async def _readline(prompt: str) -> str:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, input, prompt)


class StdoutPrinter:
    # 接收 dict 格式的事件并将运行进度格式化打印到终端
    def __init__(self) -> None:
        self._inline: bool = False
        self._run_start: float = time.monotonic()

    # 若当前行有未换行的 token，补一个换行符
    def _ensure_newline(self) -> None:
        if self._inline:
            print()
            self._inline = False

    # 根据事件 type 字段分发并格式化打印到 stdout/stderr
    async def handle(self, event: dict[str, Any]) -> None:
        t = str(event.get("type", ""))

        if t == "run.started":
            self._run_start = time.monotonic()
            print(f"[run] {event.get('run_id', '')}")

        elif t == "step.started":
            self._ensure_newline()
            print(f"[step {event.get('step')}] planning...")

        elif t == "llm.token":
            print(str(event.get("token", "")), end="", flush=True)
            self._inline = True

        elif t == "tool.call_started":
            self._ensure_newline()
            params_str = json.dumps(event.get("params", {}), ensure_ascii=False)
            print(f"[tool] {event.get('tool_name', '')} {params_str}")

        elif t == "tool.call_finished":
            print(f"[tool] {event.get('tool_name', '')} ✓  {event.get('elapsed_ms')}ms")

        elif t == "tool.call_failed":
            print(
                f"[tool] {event.get('tool_name', '')} ✗  {event.get('error_message', '')}",
                file=sys.stderr,
            )

        elif t == "step.finished":
            self._ensure_newline()
            print(f"[step {event.get('step')}] done")

        elif t == "run.finished":
            self._ensure_newline()
            elapsed = time.monotonic() - self._run_start
            print(f"[run] {event.get('status', '')}  {event.get('steps')} steps  {elapsed:.1f}s")


async def _run_async(
    goal: str,
    config: AgentConfig,
    workspace_dir: str,
    *,
    auto_approve: bool = False,
) -> int:
    client = SocketClient(config.host, config.port)
    try:
        await client.connect()
    except (ConnectionRefusedError, OSError):
        print(f"error: core not running ({config.host}:{config.port})", file=sys.stderr)
        return 1

    printer = StdoutPrinter()
    finished = asyncio.Event()
    exit_code = 0
    target_run_id: str | None = None
    subagent_run_ids: set[str] = set()
    perm_lock = asyncio.Lock()
    perm_tasks: set[asyncio.Task[None]] = set()

    async def _respond_permission(event: dict[str, Any]) -> None:
        tool_use_id = str(event.get("tool_use_id", ""))
        tool_name = str(event.get("tool_name", ""))
        preview = str(event.get("param_preview", ""))

        async with perm_lock:
            printer._ensure_newline()
            if auto_approve:
                decision = "allow_once"
                print(f"[permission] auto-approved {tool_name} ({preview})")
            elif sys.stdin.isatty():
                detail = f" ({preview})" if preview else ""
                prompt = f"[permission] {tool_name}{detail} — [y]es / [a]lways / [n]o / [d]eny: "
                try:
                    choice = (await _readline(prompt)).strip().lower()
                except (EOFError, KeyboardInterrupt):
                    choice = "n"
                decision = _DECISION_MAP.get(choice, "deny_once")
            else:
                decision = "deny_once"
                print(
                    f"[permission] denied {tool_name} in non-interactive mode (pass -y to allow)",
                    file=sys.stderr,
                )

            try:
                await client.send_command(
                    "permission.respond",
                    {"tool_use_id": tool_use_id, "decision": decision},
                )
            except (IpcError, RuntimeError, OSError):
                pass

    async def on_event(event: dict[str, Any]) -> None:
        nonlocal exit_code
        t = str(event.get("type", ""))
        ev_run_id = event.get("run_id")

        if t == "subagent.started" and event.get("parent_run_id") == target_run_id:
            if isinstance(ev_run_id, str):
                subagent_run_ids.add(ev_run_id)
            return

        if target_run_id is not None and isinstance(ev_run_id, str):
            if ev_run_id != target_run_id and ev_run_id not in subagent_run_ids:
                return

        if t == "permission.requested":
            task = asyncio.create_task(_respond_permission(event))
            perm_tasks.add(task)
            task.add_done_callback(perm_tasks.discard)
            return

        await printer.handle(event)
        if t == "run.finished" and (target_run_id is None or ev_run_id == target_run_id):
            if event.get("status") != "success":
                exit_code = 1
            finished.set()

    client.on_event(on_event)  # type: ignore[arg-type]
    loop_task = asyncio.create_task(client.run_event_loop())

    try:
        await client.send_command(
            "event.subscribe",
            {
                "topics": [
                    "run.*",
                    "step.*",
                    "tool.*",
                    "llm.token",
                    "llm.usage",
                    "permission.*",
                    "subagent.*",
                ],
                "scope": "global",
            },
        )
        print(f"[workspace] {workspace_dir}")
        started = await client.send_command(
            "agent.run",
            {"goal": goal, "workspace_dir": workspace_dir},
        )
        target_run_id = str(started["run_id"])
        await finished.wait()
    except IpcError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        for task in list(perm_tasks):
            task.cancel()
        if perm_tasks:
            await asyncio.gather(*perm_tasks, return_exceptions=True)
        loop_task.cancel()
        try:
            await loop_task
        except asyncio.CancelledError:
            pass
        await client.close()

    return exit_code


def cmd_run(
    goal: str,
    config: AgentConfig,
    workspace_dir: str,
    *,
    auto_approve: bool = False,
) -> None:
    try:
        exit_code = asyncio.run(_run_async(goal, config, workspace_dir, auto_approve=auto_approve))
    except KeyboardInterrupt:
        sys.exit(130)
    sys.exit(exit_code)
