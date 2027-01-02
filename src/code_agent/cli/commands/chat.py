from __future__ import annotations

import asyncio
import sys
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


# 在线程池中读取 stdin，避免阻塞 socket event loop
async def _readline(prompt: str) -> str:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, input, prompt)


class ChatPrinter:
    # 初始化 chat 模式的流式输出状态
    def __init__(self, client: SocketClient) -> None:
        self._client = client
        self._inline: bool = False
        self.session_id: str | None = None
        self._active_run_ids: set[str] = set()
        self._perm_lock = asyncio.Lock()
        self._perm_tasks: set[asyncio.Task[None]] = set()

    # 若当前 LLM token 尚未换行，则补一个换行
    def _ensure_newline(self) -> None:
        if self._inline:
            print()
            self._inline = False

    # 独立任务处理权限询问，避免阻塞 SocketClient.run_event_loop 读取 RPC 响应
    async def _prompt_permission(self, tool_use_id: str, tool_name: str, preview: str) -> None:
        async with self._perm_lock:
            self._ensure_newline()
            detail = f" ({preview})" if preview else ""
            prompt = f"[permission] {tool_name}{detail} — [y]es / [a]lways / [n]o / [d]eny: "
            try:
                choice = (await _readline(prompt)).strip().lower()
            except (EOFError, KeyboardInterrupt):
                choice = "n"
            decision = _DECISION_MAP.get(choice, "deny_once")
            try:
                await self._client.send_command(
                    "permission.respond",
                    {"tool_use_id": tool_use_id, "decision": decision},
                )
            except (IpcError, RuntimeError, OSError):
                pass

    # 按事件类型打印 chat 输出和等待提示
    async def handle(self, event: dict[str, Any]) -> None:
        t = str(event.get("type", ""))
        ev_session = event.get("session_id")
        if ev_session is not None and self.session_id is not None and ev_session != self.session_id:
            return

        if t == "session.waiting_for_input":
            last_run = event.get("last_run_id")
            if isinstance(last_run, str):
                self._active_run_ids.discard(last_run)
            self._ensure_newline()
            return

        if t == "session.closed":
            self._ensure_newline()
            print("session closed.")
            return

        if t == "permission.requested":
            tool_use_id = str(event.get("tool_use_id", ""))
            tool_name = str(event.get("tool_name", ""))
            preview = str(event.get("param_preview", ""))
            task = asyncio.create_task(self._prompt_permission(tool_use_id, tool_name, preview))
            self._perm_tasks.add(task)
            task.add_done_callback(self._perm_tasks.discard)
            return

        if t == "llm.token":
            print(str(event.get("token", "")), end="", flush=True)
            self._inline = True
        elif t == "tool.call_started":
            self._ensure_newline()
            print(f"[tool] {event.get('tool_name', '')}")
        elif t == "tool.call_failed":
            self._ensure_newline()
            print(
                f"[tool] {event.get('tool_name', '')} failed: {event.get('error_message', '')}",
                file=sys.stderr,
            )

    async def cancel_pending_prompts(self) -> None:
        for task in list(self._perm_tasks):
            task.cancel()
        if self._perm_tasks:
            await asyncio.gather(*self._perm_tasks, return_exceptions=True)


# 异步核心：创建绑定工作区的 chat session，循环读取用户输入并发送到 daemon
async def _chat_async(config: AgentConfig, workspace_dir: str) -> int:
    client = SocketClient(config.host, config.port)
    try:
        await client.connect()
    except (ConnectionRefusedError, OSError):
        print(f"error: core not running ({config.host}:{config.port})", file=sys.stderr)
        return 1

    printer = ChatPrinter(client)
    client.on_event(printer.handle)  # type: ignore[arg-type]
    loop_task = asyncio.create_task(client.run_event_loop())

    try:
        await client.send_command(
            "event.subscribe",
            {
                "topics": ["session.*", "run.*", "tool.*", "llm.token", "permission.*"],
                "scope": "global",
            },
        )
        created = await client.send_command(
            "session.create",
            {"mode": "chat", "workspace_dir": workspace_dir},
        )
        session_id = str(created["session_id"])
        printer.session_id = session_id
        print(f"[workspace: {created.get('workspace_dir', workspace_dir)}]")
        print(f"[session:   {session_id}]  (type /compact to compress, /exit to quit)")

        while True:
            try:
                line = await _readline("> ")
            except (EOFError, KeyboardInterrupt):
                print()
                break

            content = line.strip()
            if not content:
                continue
            if content in ("/exit", "/quit"):
                break
            if content == "/compact":
                res = await client.send_command(
                    "session.compact",
                    {"session_id": session_id, "focus": ""},
                )
                print(
                    f"[compacted] summary={res.get('summary_tokens', 0)} tokens, "
                    f"saved≈{res.get('saved_tokens', 0)} tokens"
                )
                continue

            await client.send_command(
                "session.send_message",
                {"session_id": session_id, "content": content},
            )
            printer._ensure_newline()

        await client.send_command("session.close", {"session_id": session_id})
    except IpcError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        await printer.cancel_pending_prompts()
        loop_task.cancel()
        try:
            await loop_task
        except asyncio.CancelledError:
            pass
        await client.close()
    return 0


# 执行 agent-cli chat 命令
def cmd_chat(config: AgentConfig, workspace_dir: str) -> None:
    try:
        exit_code = asyncio.run(_chat_async(config, workspace_dir))
    except KeyboardInterrupt:
        sys.exit(130)
    sys.exit(exit_code)
