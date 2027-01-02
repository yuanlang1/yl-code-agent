import asyncio
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from code_agent.core.lsp.error import (
    LspError,
    LspResponseError,
    LspTimeoutError,
    LspUnavailableError,
)
from code_agent.core.lsp.server import (
    EXTENSION_LANGUAGE_IDS,
    LspServerSpec,
    path_to_uri,
    uri_to_path,
)
from code_agent.core.lsp.transport import LspTransport

logger = logging.getLogger(__name__)

DIAGNOSTICS_DEBOUNCE_S = 0.15  # DIAGNOSTICS_DEBOUNCE_MS = 150
DIAGNOSTICS_TIMEOUT_S = 3.0  # waitForDiagnostics 3000ms 超时上限
_STREAM_LIMIT = 32 * 1024 * 1024


class _DiagnosticWaiter:
    def __init__(self, debounce_s: float) -> None:
        self._loop = asyncio.get_running_loop()
        self._debounce_s = debounce_s
        self.future: asyncio.Future[None] = self._loop.create_future()
        self._timer: asyncio.TimerHandle | None = None

    def on_published(self) -> None:
        if self.future.done():
            return

        if self._timer is not None:
            self._timer.cancel()

        self._timer = self._loop.call_later(self._debounce_s, self._resolve)

    def _resolve(self) -> None:
        self._timer = None

        if not self.future.done():
            self.future.set_result(None)

    def cancel(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

        if not self.future.done():
            self.future.cancel()


class LspClient:
    def __init__(
        self,
        spec: LspServerSpec,
        root: Path,
        *,
        python_path: str = ".venv/bin/python",
        startup_timeout: float = 30.0,
        request_timeout: float = 15.0,
        diagnostics_debounce_s: float = DIAGNOSTICS_DEBOUNCE_S,
        diagnostics_timeout_s: float = DIAGNOSTICS_TIMEOUT_S,
    ) -> None:
        self.spec = spec
        self.root = root.resolve()
        self._python_path = python_path
        self._startup_timeout = startup_timeout
        self._request_timeout = request_timeout
        self._diagnostics_debounce_s = diagnostics_debounce_s
        self._diagnostics_timeout_s = diagnostics_timeout_s

        self._proc: asyncio.subprocess.Process | None = None
        self._transport: LspTransport | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None

        self._next_id = 0
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._capabilities: dict[str, Any] = {}

        self._version: dict[Path, int] = {}
        self._diagnostics: dict[Path, list[dict[str, Any]]] = {}
        self._waiters: dict[Path, set[_DiagnosticWaiter]] = {}
        self._closed = False
        self.last_used_at: float = time.monotonic()

    def mark_used(self) -> None:
        self.last_used_at = time.monotonic()

    @property
    def diagnostics(self) -> dict[Path, list[dict[str, Any]]]:
        return dict(self._diagnostics)

    @property
    def is_alive(self) -> bool:
        return (
            not self._closed
            and self._proc is not None
            and self._proc.returncode is None
            and self._transport is not None
        )

    async def start(self) -> None:
        exe = shutil.which(self.spec.command)
        if exe is None:
            venv_candidate = self.root / ".venv" / "bin" / self.spec.command
            if venv_candidate.exists():
                exe = str(venv_candidate)
            else:
                raise LspUnavailableError(
                    f"Language server '{self.spec.command}' not found. "
                    f"Install it via `uv add --dev basedpyright`."
                )

        try:
            self._proc = await asyncio.create_subprocess_exec(
                exe,
                *self.spec.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self.root),
                env={**os.environ},
                limit=_STREAM_LIMIT,
            )
        except OSError as exc:
            raise LspUnavailableError(f"Failed to spawn '{exe}: {exc}'") from exc

        assert self._proc.stdout is not None
        assert self._proc.stdin is not None

        self._transport = LspTransport(self._proc.stdout, self._proc.stdin)
        self._reader_task = asyncio.create_task(self._reader_loop())
        self._stderr_task = asyncio.create_task(self._drain_stderr())

        try:
            await self._initialize()
        except Exception:
            await self.shutdown()
            raise

    async def _initialize(self) -> None:
        root_uri = path_to_uri(self.root)
        result = await self.request(
            "initialize",
            {
                "processId": os.getpid(),
                "rootPath": str(self.root),
                "rootUri": root_uri,
                "workspaceFolders": [{"uri": root_uri, "name": self.root.name}],
                # 关闭 Pull Diagnostics，强制 BasedPyright 主动推送 publishDiagnostics
                "initializationOptions": {
                    "disablePullDiagnostics": True,
                },
                "capabilities": {
                    "workspace": {
                        "configuration": True,
                        "workspaceFolders": True,
                        "didChangeWatchedFiles": {"dynamicRegistration": True},
                        "symbol": {},
                    },
                    "window": {
                        "workDoneProgress": True,
                    },
                    "textDocument": {
                        "synchronization": {
                            "didSave": True,
                            "willSave": False,
                            "willSaveWaitUntil": False,
                        },
                        "publishDiagnostics": {
                            "versionSupport": True,
                            "relatedInformation": True,
                        },
                        "definition": {},
                        "references": {},
                        "implementation": {},
                        "hover": {"contentFormat": ["markdown", "plaintext"]},
                        "documentSymbol": {
                            "hierarchicalDocumentSymbolSupport": True,
                        },
                        "callHierarchy": {},
                    },
                },
            },
            timeout=self._startup_timeout,
        )

        if isinstance(result, dict):
            caps = result.get("capabilities")
            if isinstance(caps, dict):
                self._capabilities = caps

        await self.notify("initialized", {})

    async def request(
        self, method: str, params: dict[str, Any], *, timeout: float | None = None
    ) -> Any:
        if not self.is_alive or self._transport is None:
            raise LspUnavailableError(f"Lsp client '{self.spec.id}' is not running")

        self.mark_used()

        self._next_id += 1
        req_id = self._next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut

        effective_timeout = timeout if timeout is not None else self._request_timeout
        try:
            await self._transport.send(
                {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
            )
            return await asyncio.wait_for(fut, timeout=effective_timeout)

        except TimeoutError as exc:
            raise LspTimeoutError(
                f"LSP request '{method}' timed out after {effective_timeout:1f}s"
            ) from exc
        finally:
            self._pending.pop(req_id, None)

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        if not self.is_alive or self._transport is None:
            raise LspUnavailableError(f"LSP client '{self.spec.id}' is not running")

        self.mark_used()
        await self._transport.send({"jsonrpc": "2.0", "method": method, "params": params})

    async def touch_file(self, path: Path, *, wait_for_diagnostics: bool = False) -> None:
        resolved = path.resolve()
        if not resolved.is_file():
            return

        self.mark_used()

        text = resolved.read_text(encoding="utf-8", errors="replace")
        uri = path_to_uri(resolved)
        language_id = EXTENSION_LANGUAGE_IDS.get(resolved.suffix.lower(), "python")

        waiter: _DiagnosticWaiter | None = None
        if wait_for_diagnostics:
            waiter = _DiagnosticWaiter(self._diagnostics_debounce_s)
            self._waiters.setdefault(resolved, set()).add(waiter)

        try:
            current_version = self._version.get(resolved)
            if current_version is None:
                self._diagnostics.pop(resolved, None)
                await self.notify(
                    "workspace/didChangeWatchedFiles",
                    {"changes": [{"uri": uri, "type": 1}]},  # type=1 created  # noqa: E501
                )
                await self.notify(
                    "textDocument/didOpen",
                    {
                        "textDocument": {
                            "uri": uri,
                            "languageId": language_id,
                            "version": 0,
                            "text": text,
                        }
                    },
                )
                self._version[resolved] = 0

            else:
                next_version = current_version + 1
                self._version[resolved] = next_version
                await self.notify(
                    "workspace/didChangeWatchedFiles", {"changes": [{"uri": uri, "type": 2}]}
                )
                await self.notify(
                    "textDocument/didChange",
                    {
                        "textDocument": {"uri": uri, "version": next_version},
                        "contentChanges": [{"text": text}],
                    },
                )

            if waiter is not None:
                try:
                    await asyncio.wait_for(waiter.future, timeout=self._diagnostics_timeout_s)
                except Exception:
                    logger.debug(
                        "lsp: waitForDiagnostics timed out after %.1fs for %s",
                        self._diagnostics_timeout_s,
                        resolved,
                    )
        finally:
            if waiter is not None:
                waiter.cancel()
                bucket = self._waiters.get(resolved)
                if bucket is not None:
                    bucket.discard(waiter)
                    if not bucket:
                        self._waiters.pop(resolved, None)

    async def _reader_loop(self) -> None:
        assert self._transport is not None

        failure: Exception | None = None

        try:
            while not self._closed:
                msg = await self._transport.receive()
                has_id = "id" in msg and msg["id"] is not None
                has_method = "method" in msg

                if has_id and not has_method:
                    self._handle_response(msg)  # response
                elif has_method and not has_id:
                    self._handle_notification(msg)  # notification
                elif has_id and has_method:
                    asyncio.create_task(self._handle_server_request(msg))  # server request
        except asyncio.CancelledError:
            pass
        except EOFError as exc:
            failure = LspUnavailableError(f"LSP server exited unexpectedly: {exc}")
        except Exception as exc:
            logger.warning("lsp: reader loop failed: %s", exc)
            failure = LspUnavailableError(f"LSP reader error: {exc}")
        finally:
            err = failure or LspUnavailableError("LSP connection closed")
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(err)
            self._pending.clear()

    def _handle_response(self, msg: dict[str, Any]) -> None:
        raw_id = msg.get("id")
        if not isinstance(raw_id, int):
            return

        fut = self._pending.get(raw_id)
        if fut is None or fut.done():
            return

        if "error" in msg and isinstance(msg["error"], dict):
            err = msg["error"]
            fut.set_exception(
                LspResponseError(
                    message=str(err.get("message", "Unknown LSP error")),
                    code=int(err.get("code", -32603)),
                    data=err.get("data"),
                )
            )
        else:
            fut.set_result(msg.get("result"))

    def _handle_notification(self, msg: dict[str, Any]) -> None:
        method = msg.get("method")
        params = msg.get("params")
        if method != "textDocument/publishDiagnostics" or not isinstance(params, dict):
            return

        uri = params.get("uri")
        raw_diags = params.get("diagnostics")
        if not isinstance(uri, str) or not isinstance(raw_diags, list):
            return

        file_path = uri_to_path(uri)
        diags = [d for d in raw_diags if isinstance(d, dict)]
        self._diagnostics[file_path] = diags

        for waiter in list(self._waiters.get(file_path, ())):
            waiter.on_published()

    async def _handle_server_request(self, msg: dict[str, Any]) -> None:
        if self._transport is None or not self.is_alive:
            return

        req_id = msg.get("id")
        method = str(msg.get("method", ""))
        params = msg.get("params")

        try:
            if method == "workspace/configuration":
                items = params.get("items", []) if isinstance(params, dict) else []
                result = [self._section_config(item) for item in items]
                await self._transport.send({"jsonrpc": "2.0", "id": req_id, "result": result})
            elif method == "workspace/applyEdit":
                await self._transport.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {"applied": False, "failureReason": "Read-only LSP client"},
                    }
                )
            elif method in ("window/workDoneProgress/create", "client/registerCapability"):
                await self._transport.send({"jsonrpc": "2.0", "id": req_id, "result": None})
            else:
                await self._transport.send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": -32601, "message": f"Method not supported: {method}"},
                    }
                )
        except LspError:
            logger.debug("lsp: failed replying to server request: %s", method)

    def _section_config(self, item: Any) -> dict[str, Any]:
        section = item.get("section", "") if isinstance(item, dict) else ""
        py_candidate = (self.root / self._python_path).resolve()
        py_settings: dict[str, Any] = {}
        if py_candidate.exists():
            py_settings["pythonPath"] = str(py_candidate)

        if section == "python":
            return py_settings
        if section in ("basedpyright", "pyright"):
            return {"analysis": {"autoSearchPaths": True, "useLibraryCodeForTypes": True}}
        if section in ("basedpyright.analysis", "pyright.analysis"):
            return {"autoSearchPaths": True, "useLibraryCodeForTypes": True}
        return {}

    async def _drain_stderr(self) -> None:
        if self._proc is None or self._proc.stderr is None:
            return

        try:
            while True:
                line = await self._proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()

                if text:
                    logger.debug("lsp[%s] stderr: %s", self.spec.id, text)
        except asyncio.CancelledError:
            pass

    async def shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True

        # clear writers
        for writers in self._waiters.values():
            for w in writers:
                w.cancel()
        self._waiters.clear()

        # notify server closed
        if self._proc is not None and self._proc.returncode is None and self._transport is not None:
            try:
                self._closed = False
                await self.request("shutdown", {}, timeout=2.0)
                await self.notify("exit", {})
            except Exception:
                pass
            finally:
                self._closed = True

        for task in (self._reader_task, self._stderr_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass

        if self._proc is not None and self._proc.returncode is None:
            try:
                self._proc.terminate()
                await asyncio.wait_for(self._proc.wait(), timeout=3.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
