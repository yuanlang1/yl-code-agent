from __future__ import annotations

import asyncio
import sys

from code_agent.core.config import AgentConfig
from code_agent.core.transport.socket_client import IpcError, SocketClient


async def _sessions_async(config: AgentConfig, workspace_dir: str | None) -> int:
    client = SocketClient(config.host, config.port)
    try:
        await client.connect()
    except (ConnectionRefusedError, OSError):
        print(f"error: core not running ({config.host}:{config.port})", file=sys.stderr)
        return 1

    loop_task = asyncio.create_task(client.run_event_loop())
    try:
        res = await client.send_command("session.list", {"workspace_dir": workspace_dir})
        sessions = res.get("sessions", [])
        if not sessions:
            scope_msg = f" in {workspace_dir}" if workspace_dir else ""
            print(f"No sessions found{scope_msg}.")
            return 0

        for s in sessions:
            sid = s.get("id", "")
            status = s.get("status", "")
            mode = s.get("mode", "")
            updated = str(s.get("updated_at", ""))[:19]
            ws = s.get("workspace_dir", "")
            title = s.get("title", "") or "(untitled)"
            print(f"{sid}  [{status:<17}]  {mode:<8}  {updated}  {ws}  {title}")
        return 0
    except IpcError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        loop_task.cancel()
        try:
            await loop_task
        except asyncio.CancelledError:
            pass
        await client.close()


def cmd_sessions(config: AgentConfig, workspace_dir: str | None = None) -> None:
    sys.exit(asyncio.run(_sessions_async(config, workspace_dir)))
