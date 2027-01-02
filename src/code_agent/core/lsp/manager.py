import asyncio
import logging
import time
from collections.abc import Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any

from code_agent.core.config import LspConfig
from code_agent.core.lsp.client import LspClient
from code_agent.core.lsp.diagnostic import format_post_edit_diagnostic
from code_agent.core.lsp.server import (
    LspServerSpec,
    find_nearest_root,
    make_python_server_spec,
    path_to_uri,
    resolve_sandbox_path,
)

logger = logging.getLogger(__name__)


class LspOperation(StrEnum):
    GO_TO_DEFINITION = "goToDefinition"
    FIND_REFERENCES = "findReferences"
    HOVER = "hover"
    DOCUMENT_SYMBOL = "documentSymbol"
    WORKSPACE_SYMBOL = "workspaceSymbol"
    GO_TO_IMPLEMENTATION = "goToImplementation"
    PREPARE_CALL_HIERARCHY = "prepareCallHierarchy"
    INCOMING_CALLS = "incomingCalls"
    OUTGOING_CALLS = "outgoingCalls"


class LspManager:
    def __init__(self, config: LspConfig) -> None:
        self._config = config
        self._spec: list[LspServerSpec] = [make_python_server_spec(config.command, config.args)]

        self._client: dict[tuple[str, Path], LspClient] = {}
        self._spawning: dict[tuple[str, Path], asyncio.Task[LspClient | None]] = {}
        self._broken: set[tuple[str, Path]] = set()
        self._bg_tasks: set[asyncio.Task[None]] = set()

    def has_clients(self, path: Path | str) -> bool:
        if not self._config.enabled:
            return False

        ext = Path(path).suffix.lower()
        return any(ext in spec.extensions for spec in self._spec)

    async def _get_clients_for_file(self, file_path: Path, workspace_root: Path) -> list[LspClient]:
        if not self._config.enabled:
            return []
        ws_root = workspace_root.resolve()
        ext = file_path.suffix.lower()
        result: list[LspClient] = []

        for spec in self._spec:
            if ext not in spec.extensions:
                continue

            root = find_nearest_root(file_path, ws_root, spec.root_markers)
            key = (spec.id, root)
            if key in self._broken:
                continue

            existing = self._client.get(key)
            if existing is not None and existing.is_alive:
                result.append(existing)
                continue

            if existing is not None:
                self._client.pop(key, None)

            inflight = self._spawning.get(key)
            if inflight is None:
                await self._evict_idle_or_excess(exclude_key=key)
                inflight = asyncio.create_task(self._spawn_client(key, spec, root))
                self._spawning[key] = inflight

            client = await inflight
            if client is not None:
                result.append(client)

        return result

    async def _spawn_client(
        self, key: tuple[str, Path], spec: LspServerSpec, root: Path
    ) -> LspClient | None:
        client = LspClient(
            spec=spec,
            root=root,
            python_path=self._config.python_path,
            startup_timeout=self._config.startup_timeout,
            request_timeout=self._config.request_timeout,
            diagnostics_debounce_s=self._config.diagnostics_debounce_ms / 1000.0,
            diagnostics_timeout_s=self._config.diagnostics_timeout,
        )

        try:
            await client.start()
            self._client[key] = client
            logger.info("lsp: spawned %s for root=%s", spec.id, root)
            return client
        except Exception as exc:
            self._broken.add(key)
            logger.warning("lsp: failed to initialize %s (%s); marking broken", spec.id, exc)
            return None
        finally:
            self._spawning.pop(key, None)

    def warm_file(self, path: Path | str, workspace_root: Path) -> None:
        if not self.has_clients(path):
            return

        ws_root = workspace_root.resolve()

        async def _bg() -> None:
            try:
                await self.touch_file(path, ws_root, wait_for_diagnostic=False)
            except Exception as exc:
                logger.debug("lsp: background warm_file ignored error for %s: %s", path, exc)

        task = asyncio.create_task(_bg())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    async def touch_file(
        self,
        path: Path | str,
        workspace_root: Path,
        *,
        wait_for_diagnostic: bool = False,
    ) -> Path:
        ws_root = workspace_root.resolve()
        resolved = resolve_sandbox_path(path, ws_root)
        clients = await self._get_clients_for_file(resolved, workspace_root=ws_root)
        if not clients:
            return resolved

        await asyncio.gather(
            *(c.touch_file(resolved, wait_for_diagnostics=wait_for_diagnostic) for c in clients),
            return_exceptions=True,
        )

        return resolved

    def diagnostic(self, workspace_root: Path) -> dict[Path, list[dict[str, Any]]]:
        ws_root = workspace_root.resolve()
        merged: dict[Path, list[dict[str, Any]]] = {}
        for client in self._client.values():
            if not client.is_alive:
                continue
            for file_path, diags in client.diagnostics.items():
                resolved = file_path.resolve()
                if resolved == ws_root or ws_root in resolved.parents:
                    merged.setdefault(resolved, []).extend(diags)

        return merged

    async def collect_edit_diagnostic(
        self, paths: Sequence[Path | str], workspace_root: Path
    ) -> str:
        if not self._config.enabled or not self._config.after_edit:
            return ""

        ws_root = workspace_root.resolve()
        touched: list[Path] = []
        for p in paths:
            if not self.has_clients(p):
                continue

            resolved = await self.touch_file(p, ws_root, wait_for_diagnostic=True)
            touched.append(resolved)

        if not touched:
            return ""

        return format_post_edit_diagnostic(
            all_diagnostic=self.diagnostic(workspace_root=ws_root),
            touched_files=touched,
            max_per_files=self._config.max_diagnostics_per_file,
            max_project_file=self._config.max_project_diagnostics_files,
        )

    async def run_operation(
        self,
        operation: LspOperation,
        file_path: Path | str,
        line: int,
        character: int,
        workspace_root: Path,
        *,
        query: str = "",
    ) -> list[Any]:
        ws_root = workspace_root.resolve()
        resolved = await self.touch_file(file_path, ws_root, wait_for_diagnostic=False)
        clients = await self._get_clients_for_file(resolved, ws_root)
        if not clients:
            return []

        uri = path_to_uri(resolved)
        position = {"line": line - 1, "character": character - 1}
        text_doc = {"uri": uri}

        results: list[Any] = []
        for client in clients:
            res = await self._dispatch_single(
                client=client,
                operation=operation,
                text_doc=text_doc,
                position=position,
                query=query,
            )
            if isinstance(res, list):
                results.extend(res)
            elif res is not None:
                results.append(res)

        return results

    async def _dispatch_single(
        self,
        *,
        client: LspClient,
        operation: LspOperation,
        text_doc: dict[str, str],
        position: dict[str, int],
        query: str,
    ) -> Any:
        if operation == LspOperation.GO_TO_DEFINITION:
            return await client.request(
                "textDocument/definition",
                {"textDocument": text_doc, "position": position},
            )

        if operation == LspOperation.FIND_REFERENCES:
            return await client.request(
                "textDocument/references",
                {
                    "textDocument": text_doc,
                    "position": position,
                    "context": {"includeDeclaration": True},
                },
            )

        if operation == LspOperation.HOVER:
            return await client.request(
                "textDocument/hover",
                {"textDocument": text_doc, "position": position},
            )

        if operation == LspOperation.DOCUMENT_SYMBOL:
            return await client.request(
                "textDocument/documentSymbol",
                {"textDocument": text_doc},
            )

        if operation == LspOperation.WORKSPACE_SYMBOL:
            return await client.request(
                "workspace/symbol",
                {"query": query},
            )

        if operation == LspOperation.GO_TO_IMPLEMENTATION:
            return await client.request(
                "textDocument/implementation",
                {"textDocument": text_doc, "position": position},
            )

        if operation == LspOperation.PREPARE_CALL_HIERARCHY:
            return await client.request(
                "textDocument/prepareCallHierarchy",
                {"textDocument": text_doc, "position": position},
            )

        if operation in (LspOperation.INCOMING_CALLS, LspOperation.OUTGOING_CALLS):
            items = await client.request(
                "textDocument/prepareCallHierarchy",
                {"textDocument": text_doc, "position": position},
            )
            if not isinstance(items, list) or not items:
                return []
            method = (
                "callHierarchy/incomingCalls"
                if operation == LspOperation.INCOMING_CALLS
                else "callHierarchy/outgoingCalls"
            )
            return await client.request(method, {"item": items[0]})

        return []

    async def _evict_idle_or_excess(self, *, exclude_key: tuple[str, Path] | None = None) -> None:
        now = time.monotonic()
        to_close: list[LspClient] = []

        if self._config.idle_ttl_s > 0:
            for key, client in list(self._client.items()):
                if key == exclude_key:
                    continue
                if now - client.last_used_at > self._config.idle_ttl_s:
                    to_close.append(client)
                    self._client.pop(key, None)

        while len(self._client) >= self._config.max_servers and self._client:
            candidates = [k for k in self._client if k != exclude_key]
            if not candidates:
                break
            oldest_key = min(candidates, key=lambda k: self._client[k].last_used_at)
            to_close.append(self._client.pop(oldest_key))

        if to_close:
            await asyncio.gather(*(c.shutdown() for c in to_close), return_exceptions=True)

    async def stop(self) -> None:
        for bg in list(self._bg_tasks):
            bg.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self._bg_tasks.clear()

        for spawn_task in list(self._spawning.values()):
            spawn_task.cancel()
        if self._spawning:
            await asyncio.gather(*self._spawning.values(), return_exceptions=True)
        self._spawning.clear()

        clients = list(self._client.values())
        self._client.clear()

        if clients:
            await asyncio.gather(*(c.shutdown() for c in clients), return_exceptions=True)
